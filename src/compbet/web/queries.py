import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from compbet import fmt
from compbet.config import Settings
from compbet.db.models import (
    Alert,
    AlertEval,
    Bookmaker,
    BookmakerEvent,
    CollectorRun,
    Event,
    OddsChange,
    PINNACLE,
    Team,
)
from compbet.detector import PinnacleMove, evaluate_outcome, fresh_after, sk_outcome
from compbet.domain import MarketKey, MarketType, Outcome, Sport
from compbet.evaluation import PAIRED, pinnacle_event
from compbet.fairodds import REQUIRED_OUTCOMES, edge, fair_odds, overround
from compbet.storage import LatestValue, QuoteKey, latest_quotes

BUCKET = timedelta(minutes=15)
BUCKETS = 96


@dataclass
class CollectorStatus:
    name: str
    ok: bool
    last_run_at: datetime | None
    last_events: int
    runs_24h: int
    errors_24h: int
    timeline: list[str]
    recent_errors: list[CollectorRun]
    recent_runs: list[CollectorRun]
    enabled: bool = True


def collector_status(
    session: Session,
    now: datetime,
    stale_minutes: int,
    disabled_codes: frozenset[str] = frozenset(),
) -> list[CollectorStatus]:
    since = now - BUCKET * BUCKETS
    result = []
    bookmakers = session.scalars(select(Bookmaker).order_by(Bookmaker.name)).all()
    for bm in bookmakers:
        base = select(CollectorRun).where(CollectorRun.bookmaker_id == bm.id)
        recent_runs = list(
            session.scalars(base.order_by(CollectorRun.started_at.desc()).limit(20))
        )
        if not recent_runs:
            continue
        recent_errors = list(
            session.scalars(
                base.where(CollectorRun.ok.is_(False))
                .order_by(CollectorRun.started_at.desc())
                .limit(10)
            )
        )
        last_good = session.scalars(
            base.where(CollectorRun.ok.is_(True), CollectorRun.events_count > 0)
            .order_by(CollectorRun.started_at.desc())
            .limit(1)
        ).first()
        window = list(session.scalars(base.where(CollectorRun.started_at >= since)))
        timeline = ["none"] * BUCKETS
        for run in window:
            idx = int((run.started_at - since) / BUCKET)
            if not 0 <= idx < BUCKETS:
                continue
            if not run.ok:
                timeline[idx] = "error"
            elif timeline[idx] == "none":
                timeline[idx] = "ok"
        ok = last_good is not None and now - last_good.started_at <= timedelta(
            minutes=stale_minutes
        )
        result.append(
            CollectorStatus(
                name=bm.name,
                ok=ok,
                last_run_at=recent_runs[0].started_at,
                last_events=recent_runs[0].events_count,
                runs_24h=len(window),
                errors_24h=sum(1 for r in window if not r.ok),
                timeline=timeline,
                recent_errors=recent_errors,
                recent_runs=recent_runs,
                enabled=bm.code not in disabled_codes,
            )
        )
    return result


# --- alerts, alert detail, markets ---------------------------------------------

HISTORY = timedelta(hours=2)
SPORT_LABELS = {Sport.FOOTBALL: "futbal", Sport.HOCKEY: "hokej", Sport.TENNIS: "tenis"}
_MARKET_ORDER = {MarketType.ONE_X_TWO: 0, MarketType.MONEYLINE: 1, MarketType.TOTAL: 2}
_ONE_X_TWO = {Outcome.HOME: "1", Outcome.DRAW: "X", Outcome.AWAY: "2"}


def sport_label(sport: str) -> str:
    try:
        return SPORT_LABELS[Sport(sport)]
    except ValueError:
        return sport


def market_label(market: MarketKey) -> str:
    if market.type == MarketType.ONE_X_TWO:
        return "1X2"
    if market.type == MarketType.MONEYLINE:
        return "Víťaz zápasu"
    return f"Počet nad/pod {fmt.line(market.line)}"


def outcome_label(market: MarketKey, outcome: Outcome, home: str, away: str) -> str:
    if market.type == MarketType.ONE_X_TWO:
        return _ONE_X_TWO[outcome]
    if market.type == MarketType.MONEYLINE:
        return home if outcome == Outcome.HOME else away
    word = "nad" if outcome == Outcome.OVER else "pod"
    return f"{word} {fmt.line(market.line)}"


@dataclass
class EventHeader:
    sport: str
    league: str
    start: datetime
    home: str
    away: str


def _header(session: Session, sk_be: BookmakerEvent, event_id: int | None) -> EventHeader:
    """Canonical event data; the bookmaker's raw names when the event is unknown."""
    event = session.get(Event, event_id) if event_id is not None else None
    if event is None:
        return EventHeader(sport_label(sk_be.sport), sk_be.league_raw, sk_be.start_time,
                           sk_be.home_raw, sk_be.away_raw)
    home = session.get(Team, event.home_team_id).name
    away = session.get(Team, event.away_team_id).name
    return EventHeader(sport_label(event.sport), event.league, event.start_time, home, away)


@dataclass
class AlertRow:
    id: int
    created_at: datetime
    bookmaker: str
    sport: str
    league: str
    home: str
    away: str
    market: str
    outcome: str
    sk_odds: Decimal
    fair_odds: Decimal
    edge: float
    status: str  # "odoslané" | "neodoslané" | "tiché"
    key: tuple = ()  # (event, market type, line, outcome) – same bet
    now: str = ""  # LiveState verdict, "" when not computed
    now_edge: float | None = None
    clv: float | None = None
    result: str | None = None  # win | loss | void | unknown
    profit: float | None = None


def alert_status(alert: Alert) -> str:
    if alert.muted:
        return "tiché"
    return "odoslané" if alert.sent else "neodoslané"


def _alert_stmt(*, sport, league, show_muted, min_edge, since, upcoming_after, bookmaker=None):
    stmt = (
        select(Alert, Event, Bookmaker.name)
        .join(Event, Event.id == Alert.event_id)
        .outerjoin(BookmakerEvent, BookmakerEvent.id == Alert.bookmaker_event_id)
        .outerjoin(Bookmaker, Bookmaker.id == BookmakerEvent.bookmaker_id)
    )
    if bookmaker:
        stmt = stmt.where(Bookmaker.code == bookmaker)
    if min_edge is not None:
        stmt = stmt.where(Alert.edge >= min_edge)
    if sport:
        stmt = stmt.where(Event.sport == sport)
    if league:
        stmt = stmt.where(Event.league == league)
    if not show_muted:
        stmt = stmt.where(Alert.muted.is_(False))
    if since is not None:
        stmt = stmt.where(Alert.created_at >= since)
    if upcoming_after is not None:
        stmt = stmt.where(Event.start_time > upcoming_after)
    return stmt


def alert_list(
    session: Session,
    *,
    sport: str | None,
    league: str | None,
    show_muted: bool,
    min_edge: float | None = None,
    since: datetime | None = None,
    upcoming_after: datetime | None = None,
    limit: int = 200,
    offset: int = 0,
    now: datetime | None = None,
    settings: Settings | None = None,
    bookmaker: str | None = None,
) -> list[AlertRow]:
    """Alerts newest first. With now + settings each row also gets its current state."""
    stmt = _alert_stmt(sport=sport, league=league, show_muted=show_muted, min_edge=min_edge,
                       since=since, upcoming_after=upcoming_after, bookmaker=bookmaker)
    rows = session.execute(
        stmt.order_by(Alert.created_at.desc(), Alert.id.desc()).offset(offset).limit(limit)
    ).all()
    team_ids = {t for _a, e, _b in rows for t in (e.home_team_id, e.away_team_id)}
    teams = {t.id: t.name for t in session.scalars(select(Team).where(Team.id.in_(team_ids)))}
    evals = {
        ev.alert_id: ev for ev in session.scalars(
            select(AlertEval).where(AlertEval.alert_id.in_([a.id for a, _e, _b in rows])))
    }
    result = []
    for a, e, bm_name in rows:
        home, away = teams[e.home_team_id], teams[e.away_team_id]
        market = MarketKey(MarketType(a.market_type), a.line)
        row = AlertRow(
            id=a.id,
            created_at=a.created_at,
            bookmaker=bm_name or "?",
            sport=sport_label(e.sport),
            league=e.league,
            home=home,
            away=away,
            market=market_label(market),
            outcome=outcome_label(market, Outcome(a.outcome), home, away),
            sk_odds=a.sk_odds,
            fair_odds=a.fair_odds,
            edge=a.edge,
            status=alert_status(a),
            key=(a.event_id, a.market_type, a.line, a.outcome),
        )
        ev = evals.get(a.id)
        if ev is not None and ev.status != "unpaired":
            row.clv, row.result, row.profit = ev.clv, ev.result, ev.profit
        if now is not None and settings is not None:
            row.now, row.now_edge = alert_now(session, a, now, settings)
        result.append(row)
    return result


def alert_count(
    session: Session, *, sport: str | None, league: str | None, show_muted: bool,
    min_edge: float | None = None, bookmaker: str | None = None,
) -> int:
    stmt = _alert_stmt(sport=sport, league=league, show_muted=show_muted, min_edge=min_edge,
                       since=None, upcoming_after=None, bookmaker=bookmaker)
    return session.scalar(select(func.count()).select_from(stmt.subquery())) or 0


def live_alerts(rows: list[AlertRow], min_edge: float | None) -> list[AlertRow]:
    """Alerts worth betting right now: newest alert per bet whose state is "good"."""
    seen: set[tuple] = set()
    out = []
    for r in rows:
        if r.key in seen:
            continue
        seen.add(r.key)
        if r.now == "good" and (min_edge is None or (r.now_edge or 0) >= min_edge):
            out.append(r)
    return out


def bookmaker_options(session: Session) -> list[tuple[str, str]]:
    """(code, name) of the non-Pinnacle bookmakers, by name (for the list filters)."""
    return [
        (b.code, b.name)
        for b in session.scalars(
            select(Bookmaker).where(Bookmaker.code != PINNACLE).order_by(Bookmaker.name)
        )
    ]


def alert_leagues(session: Session) -> list[str]:
    """Leagues that have at least one alert (for the list filter)."""
    return list(
        session.scalars(
            select(Event.league)
            .join(Alert, Alert.event_id == Event.id)
            .distinct()
            .order_by(Event.league)
        )
    )


@dataclass
class OutcomeRow:
    outcome: Outcome
    label: str
    sk_odds: Decimal | None
    pin_odds: Decimal | None
    fair: Decimal | None
    edge: float | None


@dataclass
class MarketView:
    market: MarketKey
    label: str
    rows: list[OutcomeRow]
    sk_margin: float | None
    pin_margin: float | None
    unreliable: bool
    sk_seen_seconds: int  # since the bookmaker last listed the event
    pin_seen_seconds: int | None

    def row(self, outcome: Outcome) -> OutcomeRow | None:
        return next((r for r in self.rows if r.outcome == outcome), None)


def _odds(
    quotes: dict[QuoteKey, LatestValue], market: MarketKey, outcome: Outcome
) -> Decimal | None:
    return quotes.get((market.type, market.line, outcome), (None, None))[0]


def _margin(odds: list[Decimal | None]) -> float | None:
    if any(v is None or v <= 1 for v in odds):
        return None
    return overround(odds)


def _age(now: datetime, then: datetime) -> int:
    return max(0, int((now - then).total_seconds()))


def market_view(
    session: Session,
    sk_be: BookmakerEvent,
    pin_be: BookmakerEvent | None,
    market: MarketKey,
    settings: Settings,
    now: datetime,
    *,
    sk_quotes: dict[QuoteKey, LatestValue] | None = None,
    pin_quotes: dict[QuoteKey, LatestValue] | None = None,
) -> MarketView:
    """Rows in canonical (Pinnacle) orientation; the SK side uses the swapped outcome.

    Missing / NULL quotes are None; fair odds and edges need every Pinnacle outcome.
    `sk_quotes` / `pin_quotes` let callers reuse `latest_quotes` across markets.
    """
    sk_q = latest_quotes(session, sk_be.id) if sk_quotes is None else sk_quotes
    pin_q: dict[QuoteKey, LatestValue] = {}
    if pin_be is not None:
        pin_q = latest_quotes(session, pin_be.id) if pin_quotes is None else pin_quotes
    header = _header(session, sk_be, pin_be.event_id if pin_be else sk_be.event_id)
    swapped = sk_be.swapped and pin_be is not None
    required = REQUIRED_OUTCOMES[market.type]
    sk_odds = [_odds(sk_q, market, sk_outcome(o, swapped)) for o in required]
    pin_odds = [_odds(pin_q, market, o) for o in required]
    pin_margin = _margin(pin_odds)
    fair: list[Decimal | None] = [None] * len(required)
    if pin_margin is not None:
        fair = list(fair_odds(pin_odds, settings.margin_method))
    rows = [
        OutcomeRow(
            outcome=o,
            label=outcome_label(market, o, header.home, header.away),
            sk_odds=sk,
            pin_odds=pin,
            fair=f,
            edge=edge(sk, f) if sk is not None and f is not None else None,
        )
        for o, sk, pin, f in zip(required, sk_odds, pin_odds, fair, strict=True)
    ]
    return MarketView(
        market=market,
        label=market_label(market),
        rows=rows,
        sk_margin=_margin(sk_odds),
        pin_margin=pin_margin,
        unreliable=pin_margin is not None and pin_margin > settings.max_overround,
        sk_seen_seconds=_age(now, sk_be.last_seen_at),
        pin_seen_seconds=None if pin_be is None else _age(now, pin_be.last_seen_at),
    )


@dataclass
class ChartData:
    start: datetime
    end: datetime
    series: dict[str, list[tuple[datetime, Decimal]]] = field(default_factory=dict)


def _history(
    session: Session,
    be_id: int,
    market: MarketKey,
    outcome: Outcome,
    start: datetime,
    end: datetime,
) -> list[tuple[datetime, Decimal]]:
    """Odds of one outcome in [start, end]; the value in force at `start` is put at `start`.

    NULL rows (outcome withdrawn) are skipped, so the chart holds the last known value.
    """
    key = (
        OddsChange.bookmaker_event_id == be_id,
        OddsChange.market_type == market.type.value,
        OddsChange.line.is_(None) if market.line is None else OddsChange.line == market.line,
        OddsChange.outcome == outcome.value,
    )
    before = session.scalar(
        select(OddsChange)
        .where(*key, OddsChange.observed_at < start)
        .order_by(OddsChange.observed_at.desc(), OddsChange.id.desc())
        .limit(1)
    )
    points = [(start, before.odds)] if before is not None and before.odds is not None else []
    for oc in session.scalars(
        select(OddsChange)
        .where(*key, OddsChange.observed_at >= start, OddsChange.observed_at <= end)
        .order_by(OddsChange.observed_at, OddsChange.id)
    ):
        if oc.odds is not None:
            points.append((oc.observed_at, oc.odds))
    return points


def _fair_history(
    session: Session,
    pin_be_id: int,
    market: MarketKey,
    outcome: Outcome,
    start: datetime,
    end: datetime,
    method: str,
) -> list[tuple[datetime, Decimal]]:
    """Pinnacle fair odds of `outcome` at every timestamp where all outcomes have a value."""
    outcomes = REQUIRED_OUTCOMES.get(market.type)
    if outcomes is None or outcome not in outcomes:
        return _history(session, pin_be_id, market, outcome, start, end)
    series = [_history(session, pin_be_id, market, o, start, end) for o in outcomes]
    times = sorted({t for pts in series for t, _v in pts})
    index = outcomes.index(outcome)
    current: list[Decimal | None] = [None] * len(outcomes)
    pos = [0] * len(outcomes)
    result: list[tuple[datetime, Decimal]] = []
    for t in times:
        for i, pts in enumerate(series):
            while pos[i] < len(pts) and pts[pos[i]][0] <= t:
                current[i] = pts[pos[i]][1]
                pos[i] += 1
        if all(v is not None and v > 1 for v in current):
            result.append((t, fair_odds(current, method)[index]))
    return result


_EPS = 1e-9


def _share(num: float | None, den: float | None) -> float | None:
    if num is None or den is None or den <= _EPS:
        return None
    return num / den


@dataclass
class EvalView:
    status: str
    sk_close: Decimal | None
    pin_fair_close: Decimal | None
    gap0: float
    gap_close: float | None
    clv: float | None
    verdict: str | None
    nike_share: float | None
    pin_share: float | None
    closed_share: float | None
    reaction_min: int | None
    result: str | None
    profit: float | None
    close_edge: float | None = None


def _eval_view(ev: AlertEval, alert: Alert) -> EvalView:
    gap0 = math.log(float(alert.sk_odds) / float(alert.fair_odds))
    closed = None if ev.gap_close is None else gap0 - ev.gap_close
    reaction = None
    if ev.sk_first_move_at is not None:
        reaction = max(0, int((ev.sk_first_move_at - alert.created_at).total_seconds() // 60))
    close_edge = None
    if ev.sk_close is not None and ev.pin_fair_close:
        close_edge = float(ev.sk_close / ev.pin_fair_close) - 1
    return EvalView(
        status=ev.status,
        sk_close=ev.sk_close,
        pin_fair_close=ev.pin_fair_close,
        gap0=gap0,
        gap_close=ev.gap_close,
        clv=ev.clv,
        verdict=ev.verdict,
        nike_share=_share(None if ev.sk_move is None else -ev.sk_move, closed),
        pin_share=_share(ev.pin_move, closed),
        closed_share=_share(closed, gap0),
        reaction_min=reaction,
        result=ev.result,
        profit=ev.profit,
        close_edge=close_edge,
    )


@dataclass
class AlertDetail:
    alert_id: int
    bookmaker_event_id: int
    bookmaker: str
    header: EventHeader
    market_label: str
    outcome: Outcome
    outcome_label: str
    alert_sk_odds: Decimal
    alert_fair_odds: Decimal
    alert_edge: float
    created_at: datetime
    minutes_ago: int
    muted: bool
    pairing_rejected: bool
    started: bool
    live: MarketView | None
    live_edge: float | None
    threshold: float
    # "rejected" | "started" | "unavailable" | "stale" | "unreliable" | "gone" | "muted" | "good"
    verdict: str
    sharp: PinnacleMove | None
    sharp_minutes: int | None
    sk_unchanged_minutes: int | None
    history: ChartData
    sk_url: str | None
    evaluation: EvalView | None = None
    markers: list[tuple[datetime, str]] = field(default_factory=list)


def page_fresh_after(start: datetime, now: datetime, settings: Settings) -> datetime:
    """Freshness for the detail page follows the polling cadence (ruling R7).

    Near events use the detector's limit; far events are polled only every
    far_interval_seconds, so they get that interval plus slack. The detector keeps 90 s.
    """
    if start - now <= timedelta(hours=settings.near_window_hours):
        return fresh_after(now, settings)
    slack = settings.far_interval_seconds + 60 + settings.freshness_seconds
    return now - timedelta(seconds=slack)


_VERDICTS = {"unreliable": "unreliable", "below": "gone", "muted": "muted", "loud": "good"}


@dataclass
class LiveState:
    # "rejected" | "started" | "unavailable" | "stale" | "unreliable" | "gone" | "muted" | "good"
    verdict: str
    live: "MarketView | None" = None
    live_edge: float | None = None
    pin_be: BookmakerEvent | None = None
    sk_q: dict | None = None
    sk_out: Outcome | None = None
    sharp: PinnacleMove | None = None


def _is_rejected(alert: Alert, sk_be: BookmakerEvent) -> bool:
    return sk_be.event_id != alert.event_id or sk_be.match_status not in PAIRED


def _is_started(event: Event, sk_be: BookmakerEvent, now: datetime) -> bool:
    return event.start_time <= now or sk_be.start_time <= now  # as the detector


def _live_state(
    session: Session, alert: Alert, sk_be: BookmakerEvent, event: Event, started: bool,
    now: datetime, settings: Settings, threshold: float,
) -> LiveState:
    """Current state of an alert's outcome by the detector's own rules (detail and list)."""
    if _is_rejected(alert, sk_be):  # never show live numbers of a pairing that no longer holds
        return LiveState("rejected")
    market = MarketKey(MarketType(alert.market_type), alert.line)
    outcome = Outcome(alert.outcome)
    pin_be = pinnacle_event(session, alert.event_id)
    sk_q = latest_quotes(session, sk_be.id)
    live = market_view(session, sk_be, pin_be, market, settings, now, sk_quotes=sk_q)
    row = live.row(outcome)
    live_edge = row.edge if row is not None else None
    st = LiveState("started", live, live_edge, pin_be, sk_q, sk_outcome(outcome, sk_be.swapped))
    cutoff = page_fresh_after(event.start_time, now, settings)
    if started:
        st.verdict = "started"
    elif pin_be is None or live_edge is None:
        st.verdict = "unavailable"
    elif sk_be.last_seen_at < cutoff or pin_be.last_seen_at < cutoff:
        st.verdict = "stale"
    else:
        # the detector's own rules: green only when it would alert loudly right now
        ev = evaluate_outcome(
            session,
            sk_be_id=sk_be.id,
            pin_be_id=pin_be.id,
            market=market,
            outcome=outcome,
            sk_out=st.sk_out,
            sk_odds=row.sk_odds,
            fair=row.fair,
            pin_overround=live.pin_margin,
            threshold=threshold,
            now=now,
            settings=settings,
        )
        st.verdict = _VERDICTS[ev.status]
        st.sharp = ev.sharp
    return st


def alert_now(
    session: Session, alert: Alert, now: datetime, settings: Settings
) -> tuple[str, float | None]:
    """(verdict, current edge) for the alert list; started events skip the odds work."""
    sk_be = session.get(BookmakerEvent, alert.bookmaker_event_id)
    event = session.get(Event, alert.event_id)
    started = _is_started(event, sk_be, now)
    if _is_rejected(alert, sk_be):
        return "rejected", None
    if started:
        return "started", None
    st = _live_state(session, alert, sk_be, event, started, now, settings,
                     settings.threshold_for(Sport(event.sport)))
    return st.verdict, st.live_edge


def _other_bookmakers(
    session: Session, event_id: int, exclude_be_id: int
) -> list[tuple[str, BookmakerEvent]]:
    """Other SK bookmakers' rows paired to the same canonical event, by bookmaker name."""
    return [(name, be) for name, be in session.execute(
        select(Bookmaker.name, BookmakerEvent)
        .join(Bookmaker, Bookmaker.id == BookmakerEvent.bookmaker_id)
        .where(
            BookmakerEvent.event_id == event_id,
            BookmakerEvent.match_status.in_(PAIRED),
            BookmakerEvent.id != exclude_be_id,
            Bookmaker.code != PINNACLE,
        )
        .order_by(Bookmaker.name, BookmakerEvent.id)
    )]


def alert_detail(
    session: Session, alert_id: int, now: datetime, settings: Settings
) -> AlertDetail | None:
    alert = session.get(Alert, alert_id)
    if alert is None:
        return None
    sk_be = session.get(BookmakerEvent, alert.bookmaker_event_id)
    bookmaker = session.get(Bookmaker, sk_be.bookmaker_id).name
    event = session.get(Event, alert.event_id)
    market = MarketKey(MarketType(alert.market_type), alert.line)
    outcome = Outcome(alert.outcome)
    header = _header(session, sk_be, alert.event_id)
    threshold = settings.threshold_for(Sport(event.sport))
    rejected = _is_rejected(alert, sk_be)
    started = _is_started(event, sk_be, now)
    if started:
        history = ChartData(start=alert.created_at - timedelta(minutes=30),
                            end=event.start_time + timedelta(minutes=1))
        markers = [(alert.created_at, "upozornenie"), (event.start_time, "začiatok")]
    else:
        history = ChartData(start=now - HISTORY, end=now)
        markers = [(alert.created_at, "upozornenie")]

    sharp_minutes = sk_unchanged_minutes = None
    st = _live_state(session, alert, sk_be, event, started, now, settings, threshold)
    live, live_edge, sharp, verdict = st.live, st.live_edge, st.sharp, st.verdict
    if not rejected:
        history.series[bookmaker] = _history(session, sk_be.id, market, st.sk_out,
                                             history.start, history.end)
        if st.pin_be is not None:
            history.series["Pinnacle férový"] = _fair_history(
                session, st.pin_be.id, market, outcome, history.start, history.end,
                settings.margin_method)
        for name, other in _other_bookmakers(session, alert.event_id, sk_be.id):
            history.series.setdefault(name, _history(
                session, other.id, market, sk_outcome(outcome, other.swapped),
                history.start, history.end))
        if sharp is not None:
            sharp_minutes = _age(now, sharp.at) // 60
            last_sk = st.sk_q.get((market.type, market.line, st.sk_out))
            if last_sk is not None:
                sk_unchanged_minutes = _age(now, last_sk[1]) // 60

    alert_eval = session.get(AlertEval, alert.id)
    return AlertDetail(
        alert_id=alert.id,
        bookmaker_event_id=sk_be.id,
        bookmaker=bookmaker,
        header=header,
        market_label=market_label(market),
        outcome=outcome,
        outcome_label=outcome_label(market, outcome, header.home, header.away),
        alert_sk_odds=alert.sk_odds,
        alert_fair_odds=alert.fair_odds,
        alert_edge=alert.edge,
        created_at=alert.created_at,
        minutes_ago=_age(now, alert.created_at) // 60,
        muted=alert.muted,
        pairing_rejected=rejected,
        started=started,
        live=live,
        live_edge=live_edge,
        threshold=threshold,
        verdict=verdict,
        sharp=sharp,
        sharp_minutes=sharp_minutes,
        sk_unchanged_minutes=sk_unchanged_minutes,
        history=history,
        sk_url=sk_be.url or None,
        evaluation=_eval_view(alert_eval, alert) if alert_eval is not None else None,
        markers=markers,
    )


@dataclass
class MarketsPage:
    bookmaker_event_id: int
    bookmaker: str
    header: EventHeader
    paired: bool
    views: list[MarketView]
    sk_url: str | None


def markets_page(
    session: Session, be_id: int, now: datetime, settings: Settings
) -> MarketsPage | None:
    """All markets Pinnacle and the SK bookmaker share for one pairing."""
    sk_be = session.get(BookmakerEvent, be_id)
    if sk_be is None:
        return None
    bookmaker = session.get(Bookmaker, sk_be.bookmaker_id).name
    paired = sk_be.match_status in PAIRED and sk_be.event_id is not None
    pin_be = pinnacle_event(session, sk_be.event_id) if paired else None
    header = _header(session, sk_be, sk_be.event_id if paired else None)
    views: list[MarketView] = []
    if pin_be is not None:
        sk_q = latest_quotes(session, sk_be.id)
        pin_q = latest_quotes(session, pin_be.id)
        shared = {(mt, ln) for mt, ln, _o in pin_q} & {(mt, ln) for mt, ln, _o in sk_q}
        for mt, ln in sorted(shared, key=lambda m: (_MARKET_ORDER[m[0]], m[1] or 0)):
            views.append(
                market_view(session, sk_be, pin_be, MarketKey(mt, ln), settings, now,
                            sk_quotes=sk_q, pin_quotes=pin_q)
            )
    return MarketsPage(
        bookmaker_event_id=sk_be.id,
        bookmaker=bookmaker,
        header=header,
        paired=pin_be is not None,
        views=views,
        sk_url=sk_be.url or None,
    )
