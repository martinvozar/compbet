from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from compbet.db.models import BookmakerEvent, CollectorRun, OddsChange
from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport
from compbet.storage import latest_quotes, persist_snapshot, record_failed_run

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
X12 = MarketKey(MarketType.ONE_X_TWO)


def make_event(ext="e1", home="2.10", draw="3.40", away="3.50", start=None):
    quotes = []
    for outcome, val in ((Outcome.HOME, home), (Outcome.DRAW, draw), (Outcome.AWAY, away)):
        if val is not None:
            quotes.append(Quote(X12, outcome, Decimal(val)))
    return ScrapedEvent(
        external_id=ext, sport=Sport.FOOTBALL, league="L", home="A", away="B",
        start_time=start or T0 + timedelta(days=1), quotes=tuple(quotes), url="http://x",
    )


def run(session, events, minute=0):
    t = T0 + timedelta(minutes=minute)
    return persist_snapshot(
        session, "pinnacle", events, started_at=t - timedelta(seconds=5), finished_at=t
    )


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def test_first_snapshot_writes_all_quotes(session):
    stats = run(session, [make_event()])
    assert stats.new_events == 1
    assert stats.events == 1
    assert stats.odds_changes == 3
    assert count(session, OddsChange) == 3


def test_unchanged_snapshot_writes_nothing(session):
    run(session, [make_event()], 0)
    stats = run(session, [make_event(home="2.100")], 5)
    assert stats.odds_changes == 0
    assert stats.new_events == 0
    assert count(session, OddsChange) == 3
    assert count(session, CollectorRun) == 2
    be = session.scalars(select(BookmakerEvent)).one()
    assert be.last_seen_at == T0 + timedelta(minutes=5)
    assert be.first_seen_at == T0


def test_changed_odds_appends_row(session):
    run(session, [make_event()], 0)
    run(session, [make_event(home="2.25")], 5)
    assert count(session, OddsChange) == 4
    be = session.scalars(select(BookmakerEvent)).one()
    latest = latest_quotes(session, be.id)
    assert latest[(MarketType.ONE_X_TWO, None, Outcome.HOME)] == (
        Decimal("2.25"), T0 + timedelta(minutes=5),
    )
    assert latest[(MarketType.ONE_X_TWO, None, Outcome.DRAW)][0] == Decimal("3.40")


def test_missing_outcome_writes_null(session):
    run(session, [make_event()], 0)
    run(session, [make_event(draw=None)], 5)
    be = session.scalars(select(BookmakerEvent)).one()
    key = (MarketType.ONE_X_TWO, None, Outcome.DRAW)
    assert latest_quotes(session, be.id)[key][0] is None
    assert count(session, OddsChange) == 4
    # still missing: no further NULL row
    run(session, [make_event(draw=None)], 10)
    assert count(session, OddsChange) == 4
    run(session, [make_event(draw="3.40")], 15)
    assert count(session, OddsChange) == 5
    assert latest_quotes(session, be.id)[key][0] == Decimal("3.40")


def test_absent_event_untouched(session):
    run(session, [make_event("A")], 0)
    run(session, [make_event("B")], 5)
    assert count(session, OddsChange) == 6
    nulls = session.scalar(
        select(func.count()).select_from(OddsChange).where(OddsChange.odds.is_(None))
    )
    assert nulls == 0


def test_start_time_change_updates_same_row(session):
    run(session, [make_event()], 0)
    new_start = T0 + timedelta(days=1, hours=2)
    run(session, [make_event(start=new_start)], 5)
    be = session.scalars(select(BookmakerEvent)).one()
    assert be.start_time == new_start


def test_total_line_keys(session):
    m = MarketKey(MarketType.TOTAL, Decimal("2.5"))
    ev = ScrapedEvent(
        "e1", Sport.HOCKEY, "L", "A", "B", T0 + timedelta(days=1),
        (Quote(m, Outcome.OVER, Decimal("1.90")),), None,
    )
    run(session, [ev], 0)
    run(session, [ev], 5)
    assert count(session, OddsChange) == 1
    be = session.scalars(select(BookmakerEvent)).one()
    assert (MarketType.TOTAL, Decimal("2.5"), Outcome.OVER) in latest_quotes(session, be.id)


def test_failed_run_recorded(session):
    record_failed_run(
        session, "pinnacle", started_at=T0, finished_at=T0 + timedelta(seconds=1), error="boom"
    )
    r = session.scalars(select(CollectorRun)).one()
    assert r.ok is False
    assert r.error == "boom"


def test_duplicate_quote_key_in_event_writes_once(session):
    ev = make_event(home=None, draw=None, away=None)
    q = Quote(X12, Outcome.HOME, Decimal("2.10"))
    q2 = Quote(X12, Outcome.HOME, Decimal("2.20"))
    ev = ScrapedEvent("e1", Sport.FOOTBALL, "L", "A", "B", ev.start_time, (q, q2), "u")
    stats = run(session, [ev])
    assert stats.odds_changes == 1
    assert session.scalars(select(OddsChange)).one().odds == Decimal("2.20")


def test_duplicate_external_id_in_snapshot(session):
    stats = run(session, [make_event(), make_event()])
    assert stats.events == 1
    assert count(session, OddsChange) == 3
    assert count(session, BookmakerEvent) == 1


def test_failure_rolls_back_and_failed_run_recorded(session, monkeypatch):
    import compbet.storage as storage

    real = storage._row
    calls = []

    def boom(*a, **k):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("fail")
        return real(*a, **k)

    monkeypatch.setattr(storage, "_row", boom)
    try:
        run(session, [make_event()])
        raise AssertionError("expected failure")
    except RuntimeError:
        pass
    record_failed_run(
        session, "pinnacle", started_at=T0, finished_at=T0, error="fail"
    )
    assert count(session, OddsChange) == 0
    assert session.scalars(select(CollectorRun)).one().ok is False


def test_high_precision_odds_do_not_spam_rows(session):
    run(session, [make_event(home="1.9090909")], 0)
    stats = run(session, [make_event(home="1.9090909")], 5)
    assert stats.odds_changes == 0
    rows = session.scalars(
        select(OddsChange).where(OddsChange.outcome == "home")
    ).all()
    assert len(rows) == 1 and rows[0].odds == Decimal("1.909")
