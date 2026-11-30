# compbet – Milestone 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A 24/7 Docker service that scrapes pre-match odds from Pinnacle and Tipsport.sk, stores every odds change losslessly, matches events across bookmakers, and sends a Telegram alert when Tipsport's odds beat Pinnacle's margin-free odds by ≥ 3 %.

**Architecture:** One Python package `compbet`. Isolated collectors (one per bookmaker) return normalized `ScrapedEvent`s; `storage` writes only changes to PostgreSQL plus a `collector_run` row per run; Pinnacle events become canonical `event`s; the matcher links Tipsport events to them (learned aliases, manual confirmation via CLI); the detector computes edges and the notifier sends Telegram messages. An asyncio runner schedules everything.

**Tech Stack:** Python 3.12, httpx (async), SQLAlchemy 2.0 + Alembic, psycopg 3, PostgreSQL 16, rapidfuzz, pydantic-settings, pytest + pytest-asyncio + respx, Docker Compose.

**Spec:** [docs/superpowers/specs/2026-11-30-compbet-design.md](../specs/2026-11-30-compbet-design.md) (Slovak)

**Out of scope for this milestone (Milestone 2):** Fortuna SK and Niké collectors, match results, CLV/evaluation, Streamlit dashboard, kalibrácia.

## Global Constraints

- Data is never deleted automatically; odds stored as changes only, lossless (first seen, every change, and disappearance of an outcome as a `NULL` odds row).
- All datetimes stored and compared as timezone-aware UTC.
- Odds are `Decimal` in Python, `Numeric(8,3)` in the DB.
- Tracked events: start within 48 h. Near window ≤ 6 h polled every 45 s ± 10 s jitter; far window 6–48 h polled every 7 min ± 60 s jitter.
- Alert only if: edge ≥ threshold (default `0.03`, per-sport override), both quotes seen within the last 90 s, event not started, match status `auto` or `manual`. Re-alert same outcome only if edge rose by ≥ 0.02 since last alert.
- Compare only identical markets: `1x2` (regulation time) ↔ `1x2`, `moneyline` ↔ `moneyline`, `total` only with exactly equal line; quarter lines (x.25 / x.75) are dropped by collectors.
- Margin removal: proportional (`p_i = (1/o_i) / Σ(1/o_j)`), behind a replaceable function.
- Politeness over coverage: on collector error exponential backoff 60 s → max 600 s; no captcha solvers, no IP rotation. Playwright allowed only to obtain cookies/session if plain HTTP is refused.
- If a collector has had no successful non-empty run for 15 min → one Telegram warning (and one "recovered" message). Stale Pinnacle automatically stops alerts via the 90 s freshness rule.
- Daily `pg_dump` backup to `./backups`, keep 14 days.
- Secrets only in `.env` (not committed): `DATABASE_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

## Review Focus

1. Bookmaker suspends a market (outcome missing or odds ≤ 1.0) → stored as `NULL` odds row; detector never alerts on a market with any outcome missing/NULL. (Task 3, Task 8)
2. Collector request "succeeds" but returns an error/blocked page or unparseable JSON → `CollectorError`, recorded as failed run, nothing written to odds. (Task 5, Task 6)
3. Event start time moved (postponed) → same `bookmaker_event` updated, no duplicate canonical event, match kept. (Task 3, Task 7)
4. Same club name in different sports (Slovan Bratislava football vs hockey) → never matched across sports. (Task 7)
5. Local times in Tipsport payload (Europe/Bratislava, incl. DST change) → converted to correct UTC. (Task 6)

---

## File Structure

```
pyproject.toml                 deps, pytest config
.env.example                   required env vars
Dockerfile, docker-compose.yml, docker/backup.sh
alembic.ini, migrations/       Alembic env + initial revision
src/compbet/
  config.py                    Settings (pydantic-settings)
  domain.py                    enums + ScrapedEvent/Quote/MarketKey
  db/models.py                 SQLAlchemy models + UTCDateTime type
  db/session.py                engine/session factory
  storage.py                   persist_snapshot, record_failed_run
  fairodds.py                  remove_margin, REQUIRED_OUTCOMES
  collectors/base.py           Collector protocol, CollectorError, parse helpers
  collectors/pinnacle.py
  collectors/tipsport.py
  matching/normalize.py        normalize_name
  matching/matcher.py          canonical events, matching, aliases, confirm/reject
  detector.py                  Edge, find_edges, record_new_alerts
  notify/telegram.py           format_alert, TelegramNotifier
  health.py                    stale collector check
  runner.py                    asyncio scheduler, entrypoint
  cli.py                       manual matching commands
tests/ (mirrors src), tests/fixtures/{pinnacle,tipsport}/*.json
```

---

### Task 1: Project skeleton, config, domain types

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`, `src/compbet/__init__.py`, `src/compbet/config.py`, `src/compbet/domain.py`
- Test: `tests/test_domain.py`, `tests/test_config.py`

**Interfaces:**
- Produces:
  - `class Sport(StrEnum)`: `FOOTBALL="football"`, `HOCKEY="hockey"`, `TENNIS="tennis"`
  - `class MarketType(StrEnum)`: `ONE_X_TWO="1x2"` (regulation time), `MONEYLINE="moneyline"` (incl. OT / match winner), `TOTAL="total"`
  - `class Outcome(StrEnum)`: `HOME, DRAW, AWAY, OVER, UNDER` (values lowercase)
  - `@dataclass(frozen=True) MarketKey(type: MarketType, line: Decimal | None = None)`; `__post_init__` raises `ValueError` if `TOTAL` has `line is None` or non-TOTAL has a line.
  - `@dataclass(frozen=True) Quote(market: MarketKey, outcome: Outcome, odds: Decimal)`
  - `@dataclass(frozen=True) ScrapedEvent(external_id: str, sport: Sport, league: str, home: str, away: str, start_time: datetime, quotes: tuple[Quote, ...], url: str | None = None)`; `__post_init__` raises `ValueError` if `start_time.tzinfo is None`.
  - `class Settings(BaseSettings)`: `database_url: str`, `telegram_bot_token: str = ""`, `telegram_chat_id: str = ""`, `edge_threshold: float = 0.03`, `edge_threshold_by_sport: dict[str, float] = {}`, `realert_step: float = 0.02`, `freshness_seconds: int = 90`, `near_window_hours: int = 6`, `far_window_hours: int = 48`, `near_interval_seconds: int = 45`, `far_interval_seconds: int = 420`, `stale_minutes: int = 15`; `def threshold_for(self, sport: Sport) -> float`.

- [ ] **Step 1:** Create `pyproject.toml` (src layout, deps from Tech Stack, dev extras `pytest pytest-asyncio respx`, `asyncio_mode = "auto"`), `.gitignore` (`.venv/ .env backups/ __pycache__/`), `.env.example`. Run `python -m venv .venv; .venv\Scripts\pip install -e .[dev]`. Expected: install succeeds.
- [ ] **Step 2: Write failing tests**

```python
def test_total_requires_line():
    with pytest.raises(ValueError): MarketKey(MarketType.TOTAL)
def test_1x2_rejects_line():
    with pytest.raises(ValueError): MarketKey(MarketType.ONE_X_TWO, Decimal("2.5"))
def test_event_requires_aware_start():
    with pytest.raises(ValueError):
        ScrapedEvent("1", Sport.FOOTBALL, "L", "A", "B", datetime(2026, 12, 1, 18, 0), ())
def test_threshold_override():
    s = Settings(database_url="sqlite://", edge_threshold_by_sport={"tennis": 0.05})
    assert s.threshold_for(Sport.TENNIS) == 0.05
    assert s.threshold_for(Sport.FOOTBALL) == 0.03
```

- [ ] **Step 3:** Run `pytest tests/test_domain.py tests/test_config.py -v` → FAIL (import errors).
- [ ] **Step 4:** Implement `domain.py` and `config.py` per Interfaces.
- [ ] **Step 5:** Run same command → PASS.
- [ ] **Step 6: Commit** `git add -A; git commit -m "feat: project skeleton, settings and domain types"`

---

### Task 2: Database models, session, initial migration

**Files:**
- Create: `src/compbet/db/__init__.py`, `src/compbet/db/models.py`, `src/compbet/db/session.py`, `alembic.ini`, `migrations/env.py`, `migrations/versions/0001_initial.py`
- Test: `tests/conftest.py`, `tests/db/test_models.py`

**Interfaces:**
- Consumes: domain enums (Task 1).
- Produces (SQLAlchemy 2.0 declarative, table names in snake_case):
  - `UTCDateTime(TypeDecorator)`: stores aware datetimes; on read returns aware UTC (naive from SQLite → `replace(tzinfo=UTC)`); on write rejects naive with `ValueError`.
  - `Bookmaker(id, code: str unique, name: str)`; constants `PINNACLE="pinnacle"`, `TIPSPORT_SK="tipsport_sk"`; `ensure_bookmaker(session, code, name) -> Bookmaker`.
  - `Team(id, sport, name)` unique `(sport, name)`.
  - `TeamAlias(id, bookmaker_id, sport, alias, team_id)` unique `(bookmaker_id, sport, alias)`.
  - `Event(id, sport, league, home_team_id, away_team_id, start_time, status: str="scheduled", home_score: int|None, away_score: int|None, result_detail: str|None)`.
  - `BookmakerEvent(id, bookmaker_id, external_id, sport, league_raw, home_raw, away_raw, start_time, url, first_seen_at, last_seen_at, event_id: int|None, match_status: str="unmatched", match_confidence: float|None, swapped: bool=False)` unique `(bookmaker_id, external_id)`. `match_status` ∈ `unmatched|pending|auto|manual|rejected`.
  - `OddsChange(id, bookmaker_event_id, market_type, line: Numeric(6,2)|None, outcome, odds: Numeric(8,3)|None, observed_at)` index `(bookmaker_event_id, market_type, line, outcome, observed_at)`. `odds=None` = outcome not offered.
  - `CollectorRun(id, bookmaker_id, started_at, finished_at, ok: bool, events_count: int, error: str|None)`.
  - `Alert(id, bookmaker_event_id, event_id, market_type, line, outcome, sk_odds, fair_odds, edge: float, created_at, sent: bool=False)`.
  - `session.py`: `make_engine(url: str) -> Engine`, `make_session_factory(engine) -> sessionmaker[Session]`.
  - `tests/conftest.py` fixture `session` → in-memory SQLite, `Base.metadata.create_all`.

- [ ] **Step 1: Write failing tests**

```python
def test_naive_datetime_rejected(session): ...  # flush CollectorRun with naive started_at -> ValueError
def test_datetime_roundtrip_is_utc(session):    # store 2026-12-01T18:00+01:00, read back == 17:00 UTC, tzinfo is UTC
def test_bookmaker_event_unique(session):       # same (bookmaker_id, external_id) twice -> IntegrityError
def test_ensure_bookmaker_idempotent(session):  # called twice -> same id, one row
```

- [ ] **Step 2:** `pytest tests/db -v` → FAIL.
- [ ] **Step 3:** Implement models and session. Write `migrations/versions/0001_initial.py` creating all tables (autogenerate against a local Postgres from `docker compose up -d db` is fine; commit the generated file).
- [ ] **Step 4:** `pytest tests/db -v` → PASS. Then `docker compose up -d db` (compose file from Task 12 may be created early with only `db`) and `alembic upgrade head` → exits 0.
- [ ] **Step 5: Commit** `git commit -am "feat: database models and initial migration"` (add new files first).

---

### Task 3: Lossless storage of snapshots

**Files:**
- Create: `src/compbet/storage.py`
- Test: `tests/test_storage.py`

**Interfaces:**
- Consumes: models (Task 2), `ScrapedEvent` (Task 1).
- Produces:
  - `@dataclass PersistStats(events: int, new_events: int, odds_changes: int)`
  - `persist_snapshot(session: Session, bookmaker_code: str, events: list[ScrapedEvent], *, started_at: datetime, finished_at: datetime) -> PersistStats` — upserts `BookmakerEvent` by `(bookmaker, external_id)` (updates raw names, league, start_time, url, `last_seen_at=finished_at`); inserts `OddsChange` with `observed_at=finished_at` only when the latest stored value for that `(market_type, line, outcome)` differs or is missing; for any key whose latest value is non-NULL but is absent from this event's quotes, inserts a `NULL` row. Events absent from the snapshot are untouched. Writes `CollectorRun(ok=True, events_count=len(events))`. Commits.
  - `record_failed_run(session, bookmaker_code, *, started_at, finished_at, error: str) -> None`
  - `latest_quotes(session, bookmaker_event_id: int) -> dict[tuple[MarketType, Decimal|None, Outcome], tuple[Decimal|None, datetime]]` (value + observed_at of latest row per key; used by detector).

- [ ] **Step 1: Write failing tests**

```python
def test_first_snapshot_writes_all_quotes(session)        # 1 event, 3 quotes -> 3 OddsChange, stats.new_events == 1
def test_unchanged_snapshot_writes_nothing(session)       # same snapshot twice -> still 3 rows; last_seen_at advanced; 2 CollectorRun rows
def test_changed_odds_appends_row(session)                # home 2.10 -> 2.25 -> 4 rows; latest_quotes home == Decimal("2.25")
def test_missing_outcome_writes_null(session)             # second snapshot lacks draw -> NULL row; third snapshot draw back at 3.40 -> new row 3.40
def test_absent_event_untouched(session)                  # event A in run1, only B in run2 -> no NULL rows for A
def test_start_time_change_updates_same_row(session)      # start moved +2h -> still 1 BookmakerEvent, start_time updated
def test_failed_run_recorded(session)                     # record_failed_run -> CollectorRun ok False, error text kept
```

- [ ] **Step 2:** `pytest tests/test_storage.py -v` → FAIL.
- [ ] **Step 3:** Implement `storage.py`. Load latest values for the snapshot's bookmaker_events in one query (window function or `DISTINCT ON`-free max(observed_at) join, must work on SQLite and Postgres).
- [ ] **Step 4:** `pytest tests/test_storage.py -v` → PASS.
- [ ] **Step 5: Commit** `feat: lossless odds-change storage and collector runs`

---

### Task 4: Fair odds

**Files:**
- Create: `src/compbet/fairodds.py`
- Test: `tests/test_fairodds.py`

**Interfaces:**
- Produces:
  - `REQUIRED_OUTCOMES: dict[MarketType, tuple[Outcome, ...]]` = `{ONE_X_TWO: (HOME, DRAW, AWAY), MONEYLINE: (HOME, AWAY), TOTAL: (OVER, UNDER)}`
  - `remove_margin(odds: Sequence[Decimal]) -> list[Decimal]` — proportional; returns fair odds (`1/p_i`) rounded to 4 places; raises `ValueError` if any odds ≤ 1 or fewer than 2 values.
  - `edge(offered: Decimal, fair: Decimal) -> float` = `float(offered / fair - 1)`.

- [ ] **Step 1: Write failing tests**

```python
def test_two_way_equal():   assert remove_margin([Decimal("1.90"), Decimal("1.90")]) == [Decimal("2.0000"), Decimal("2.0000")]
def test_three_way_sums_to_one():
    fair = remove_margin([Decimal("2.10"), Decimal("3.40"), Decimal("3.60")])
    assert abs(sum(1 / f for f in fair) - 1) < Decimal("0.001")
def test_rejects_bad_odds():
    with pytest.raises(ValueError): remove_margin([Decimal("1.00"), Decimal("5")])
def test_edge(): assert edge(Decimal("2.45"), Decimal("2.10")) == pytest.approx(0.1667, abs=1e-4)
```

- [ ] **Step 2:** run → FAIL. **Step 3:** implement. **Step 4:** run → PASS.
- [ ] **Step 5: Commit** `feat: proportional margin removal and edge`

---

### Task 5: Pinnacle collector

**Files:**
- Create: `src/compbet/collectors/__init__.py`, `src/compbet/collectors/base.py`, `src/compbet/collectors/pinnacle.py`, `tests/fixtures/pinnacle/*.json`
- Test: `tests/collectors/test_pinnacle.py`

**Interfaces:**
- Consumes: domain types (Task 1).
- Produces:
  - `class CollectorError(Exception)`
  - `class Collector(Protocol)`: `code: str`; `name: str`; `async def fetch(self, client: httpx.AsyncClient, now: datetime, window_hours: int) -> list[ScrapedEvent]` — returns only events with `now < start_time <= now + window_hours`; raises `CollectorError` on HTTP error, non-JSON, or JSON missing expected keys.
  - `base.parse_odds(value: str | float | int) -> Decimal` — accepts `"2,45"`, `"2.45"`, `2.45`; raises `ValueError` on ≤ 1.0.
  - `base.is_quarter_line(line: Decimal) -> bool` — True for `x.25`/`x.75`.
  - `PinnacleCollector(code="pinnacle", name="Pinnacle")` + pure function `parse_pinnacle(matchups: list[dict], markets: list[dict], sport: Sport) -> list[ScrapedEvent]`.

- [ ] **Step 1: Recon.** Open pinnacle.com in the browser (chrome-devtools MCP or manual DevTools), find the JSON calls. Expected starting point (verify): `https://guest.api.arcadia.pinnacle.com/0.1/sports/{sportId}/matchups` and `.../markets/straight`, header `X-API-Key` taken from the site's JS. Record in `collectors/pinnacle.py` docstring: endpoints, sport IDs for football/hockey/tennis, header, how the key is obtained, how regulation-time 1X2 vs moneyline (incl. OT) and totals are identified, American vs decimal price format. Save one real response per endpoint per sport (trimmed to ~5 events) into `tests/fixtures/pinnacle/`.
- [ ] **Step 2: Write failing tests** (values taken from the saved fixtures)

```python
def test_parse_football_1x2_and_totals()     # known event: home/away names, UTC start, 1x2 three quotes, total 2.5 over/under
def test_hockey_regulation_vs_moneyline()    # hockey event yields both ONE_X_TWO (3 outcomes) and MONEYLINE (2 outcomes) as separate markets
def test_quarter_lines_dropped()             # no TOTAL quote with line 2.25/2.75
def test_live_and_specials_skipped()         # live matchups and non-match specials not returned
def test_parse_odds_comma():                 assert parse_odds("2,45") == Decimal("2.45")
async def test_fetch_html_response_raises(respx_mock)   # 200 with text/html body -> CollectorError
async def test_fetch_filters_window(respx_mock)          # fixture served; window_hours=6 returns only events within 6 h of `now`
```

- [ ] **Step 3:** run `pytest tests/collectors/test_pinnacle.py -v` → FAIL.
- [ ] **Step 4:** Implement `base.py` and `pinnacle.py` (convert American odds to decimal if the API returns them; set request headers like a normal browser).
- [ ] **Step 5:** run → PASS. Then manual live check: `python -c "import asyncio,httpx,datetime as d; from compbet.collectors.pinnacle import PinnacleCollector as P; print(len(asyncio.run(P().fetch(httpx.AsyncClient(), d.datetime.now(d.UTC), 6))))"` → prints a positive number.
- [ ] **Step 6: Commit** `feat: Pinnacle collector`

---

### Task 6: Tipsport.sk collector

**Files:**
- Create: `src/compbet/collectors/tipsport.py`, `tests/fixtures/tipsport/*.json`
- Test: `tests/collectors/test_tipsport.py`

**Interfaces:**
- Consumes: `Collector`, `CollectorError`, `parse_odds`, `is_quarter_line` (Task 5).
- Produces: `TipsportCollector(code="tipsport_sk", name="Tipsport")`, pure `parse_tipsport(payload: dict, sport: Sport) -> list[ScrapedEvent]`; `url` = public match page on tipsport.sk.

- [ ] **Step 1: Recon.** In tipsport.sk DevTools find the JSON endpoints for pre-match lists of football, hockey, tennis (likely under `/rest/...`; may require a session cookie from the homepage). Document in module docstring: endpoints, required cookies/headers, how match winner / regulation 1X2 / totals are labelled, time format and zone. If plain HTTP is refused, use Playwright only to load the homepage and copy cookies into the httpx client (re-acquire on 401/403). Save trimmed real responses as fixtures.
- [ ] **Step 2: Write failing tests**

```python
def test_parse_football_1x2_and_totals()            # values from fixture
def test_hockey_regulation_1x2_vs_winner()          # "zápas" 1X2 = ONE_X_TWO; winner incl. OT (if offered) = MONEYLINE
def test_tennis_winner_is_moneyline()
def test_local_time_converted_to_utc()              # fixture start "2026-12-01 18:00" Bratislava -> 17:00 UTC
def test_local_time_dst_summer()                    # "2026-07-01 18:00" -> 16:00 UTC (use synthetic payload)
def test_suspended_outcome_omitted()                # outcome flagged suspended/locked or odds 1.00 -> not in quotes
async def test_fetch_blocked_page_raises(respx_mock) # 403 or HTML -> CollectorError
```

- [ ] **Step 3:** run → FAIL. **Step 4:** implement (time conversion via `zoneinfo.ZoneInfo("Europe/Bratislava")` if payload is local). **Step 5:** run → PASS; manual live check as in Task 5.
- [ ] **Step 6: Commit** `feat: Tipsport.sk collector`

---

### Task 7: Event matching with learned aliases

**Files:**
- Create: `src/compbet/matching/__init__.py`, `src/compbet/matching/normalize.py`, `src/compbet/matching/matcher.py`
- Test: `tests/matching/test_normalize.py`, `tests/matching/test_matcher.py`

**Interfaces:**
- Consumes: models (Task 2), `persist_snapshot` (tests use it to set up data).
- Produces:
  - `normalize_name(name: str) -> str` — lowercase, strip diacritics, drop tokens `fc fk sk hc hk mfk afc cf sc ac as` and punctuation, collapse spaces; tennis "Novak Djokovic" and "Djokovic N." both → comparable form (surname-first handling: if a token is a single letter + ".", drop it).
  - `ensure_canonical_events(session: Session) -> int` — for every Pinnacle `BookmakerEvent` without `event_id`: get-or-create `Team`s by `(sport, home_raw/away_raw)`, create `Event`, set `event_id`, `match_status="auto"`, `match_confidence=1.0`. Also syncs `Event.start_time` from Pinnacle start. Returns count created.
  - `score_candidate(home: str, away: str, ev_home: str, ev_away: str, sport: Sport) -> tuple[float, bool]` — rapidfuzz `token_sort_ratio` on normalized names; score = min(home score, away score); for `TENNIS` also tries swapped order and returns `(best, swapped)`.
  - `match_unmatched(session: Session, bookmaker_code: str, now: datetime) -> MatchStats(auto: int, pending: int, unmatched: int)` — for that bookmaker's events with status `unmatched` and `start_time > now`: candidates = `Event`s of same sport with `|start diff| ≤ 15 min` (football, hockey) or `≤ 6 h` (tennis); if an exact `TeamAlias` exists for both names → score 100. `auto` if best ≥ 90 and (no second or best − second ≥ 10); `pending` if best ≥ 70 (store best candidate `event_id` + confidence but alerts must ignore it); else stays `unmatched` (retried next cycle). On `auto`, learn aliases.
  - `candidates(session, bookmaker_event_id: int, limit: int = 5) -> list[tuple[Event, float, bool]]`
  - `confirm_match(session, bookmaker_event_id: int, event_id: int, swapped: bool = False) -> None` — status `manual`, learn `TeamAlias` for both names.
  - `reject_match(session, bookmaker_event_id: int) -> None` — status `rejected`, `event_id=None`.

- [ ] **Step 1: Write failing tests**

```python
def test_normalize(): assert normalize_name("ŠK Slovan Bratislava") == normalize_name("Slovan Bratislava")
def test_canonical_event_created_from_pinnacle(session)
def test_pinnacle_start_change_updates_event_no_duplicate(session)        # Review Focus 3
def test_exact_names_auto_match(session)
def test_close_names_pending(session)                                      # "Spartak Trnava" vs "Trnava" -> pending, not auto
def test_different_sport_never_matched(session)                            # football Slovan vs hockey Slovan same time -> unmatched (Review Focus 4)
def test_start_time_outside_tolerance_unmatched(session)                   # football 30 min apart
def test_tennis_swapped_order(session)                                     # SK "B - A" vs Pinnacle "A - B" -> auto, swapped True
def test_confirm_learns_alias_next_event_auto(session)                     # confirm pending, new event with same names next week -> auto
def test_ambiguous_two_candidates_not_auto(session)                        # two events both score ≥ 90 within 10 -> pending
```

- [ ] **Step 2:** run → FAIL. **Step 3:** implement. **Step 4:** run → PASS.
- [ ] **Step 5: Commit** `feat: cross-bookmaker event matching with alias learning`

---

### Task 8: Edge detector and alert dedupe

**Files:**
- Create: `src/compbet/detector.py`
- Test: `tests/test_detector.py`

**Interfaces:**
- Consumes: `latest_quotes` (Task 3), `remove_margin`, `edge`, `REQUIRED_OUTCOMES` (Task 4), models, `Settings` (Task 1).
- Produces:
  - `@dataclass(frozen=True) PinnacleMove(old: Decimal, new: Decimal, at: datetime)`
  - `@dataclass(frozen=True) Edge(bookmaker_event_id: int, event_id: int, bookmaker_name: str, sport: Sport, league: str, home: str, away: str, start_time: datetime, url: str | None, market: MarketKey, outcome: Outcome, sk_odds: Decimal, fair_odds: Decimal, edge: float, pinnacle_move: PinnacleMove | None)` — names/league from canonical event.
  - `find_edges(session: Session, now: datetime, settings: Settings) -> list[Edge]` — for each non-Pinnacle `BookmakerEvent` with status `auto|manual`, `start_time > now`: for each market present at both bookmakers (same type, same line) where all `REQUIRED_OUTCOMES` have latest non-NULL odds at Pinnacle; Pinnacle quotes and SK quote must both have `last_seen_at ≥ now − freshness_seconds`; if `swapped`, map SK HOME↔AWAY. Emit when `edge ≥ settings.threshold_for(sport)`. `pinnacle_move` = previous→latest Pinnacle value for that outcome if latest change is within 15 min, else `None`.
  - `record_new_alerts(session: Session, edges: list[Edge], now: datetime, realert_step: float) -> list[tuple[Edge, Alert]]` — inserts `Alert` only if no earlier alert for the same `(bookmaker_event_id, market_type, line, outcome)` or new edge ≥ last alert edge + `realert_step`. Commits.

- [ ] **Step 1: Write failing tests** (setup via `persist_snapshot` + `ensure_canonical_events` + `match_unmatched`)

```python
def test_edge_found(session)                       # Pinnacle 1x2 2.20/3.40/3.30, Tipsport home 2.60 -> 1 Edge, edge ≈ 2.60/fair-1, ≥ 0.03
def test_below_threshold_ignored(session)
def test_stale_pinnacle_no_edge(session)           # Pinnacle last_seen 120 s ago
def test_pinnacle_null_outcome_no_edge(session)    # Pinnacle draw suspended (NULL) -> no edge (Review Focus 1)
def test_pending_match_no_edge(session)
def test_started_event_no_edge(session)
def test_different_total_lines_not_compared(session)   # Pinnacle 2.5, Tipsport 3.5 -> nothing
def test_swapped_maps_outcomes(session)            # tennis swapped: SK AWAY compared to Pinnacle HOME
def test_pinnacle_move_reported(session)           # Pinnacle home 2.40 -> 2.15 five min ago -> PinnacleMove(2.40, 2.15, ...)
def test_dedupe_and_realert(session)               # same edge twice -> 1 alert; edge +0.025 -> second alert
```

- [ ] **Step 2:** run → FAIL. **Step 3:** implement. **Step 4:** run → PASS.
- [ ] **Step 5: Commit** `feat: edge detector with freshness rules and alert dedupe`

---

### Task 9: Telegram notifier

**Files:**
- Create: `src/compbet/notify/__init__.py`, `src/compbet/notify/telegram.py`
- Test: `tests/notify/test_telegram.py`

**Interfaces:**
- Consumes: `Edge` (Task 8).
- Produces:
  - `format_alert(edge: Edge) -> str` — Slovak, times in Europe/Bratislava. Exact shape:
    `{icon} {home} – {away} ({league}), {dd.mm. HH:MM}\n{bookmaker}: {outcome_label} {sk_odds} | Pinnacle férový {fair_odds} | +{edge%:.1f} %\nPinnacle pohyb pred {n} min ({old} → {new})\n{url}` — icon ⚽/🏒/🎾; outcome labels `1`, `X`, `2`, `nad {line}`, `pod {line}`, for moneyline `víťaz {name}`; the movement line omitted when `pinnacle_move is None`; url line omitted when `None`.
  - `class TelegramNotifier(token: str, chat_id: str, client: httpx.AsyncClient)`: `async send(text: str) -> None` — POST `https://api.telegram.org/bot{token}/sendMessage` json `{"chat_id", "text", "disable_web_page_preview": True}`; on non-2xx raises `NotifyError`. If token empty → logs and no-op.

- [ ] **Step 1: Write failing tests**

```python
def test_format_football_home():   # Slovan–Trnava, 1, 2.45 vs 2.10, +16.7 %, move 2.40→2.15 3 min ago -> exact expected string
def test_format_total_no_move_no_url()
async def test_send_posts(respx_mock)        # asserts URL and JSON body
async def test_send_error_raises(respx_mock) # 400 -> NotifyError
```

- [ ] **Step 2:** run → FAIL. **Step 3:** implement. **Step 4:** run → PASS.
- [ ] **Step 5: Commit** `feat: Telegram alert formatting and sending`

---

### Task 10: Collector health and runner

**Files:**
- Create: `src/compbet/health.py`, `src/compbet/runner.py`
- Test: `tests/test_health.py`, `tests/test_runner.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `stale_collectors(session, codes: list[str], now: datetime, stale_minutes: int) -> list[str]` — codes whose last `CollectorRun(ok=True, events_count>0)` is older than `stale_minutes` (or never, if any run exists older than that).
  - `class HealthTracker`: `def transitions(self, stale: list[str]) -> list[str]` returns Slovak messages only on state change: `"⚠️ {name}: žiadne dáta {n} min"` / `"✅ {name}: dáta opäť prichádzajú"`.
  - `async run_collector_once(collector: Collector, window_hours: int, session_factory, client, now: datetime) -> bool` — calls `fetch`; success → `persist_snapshot`; `CollectorError`/`httpx.HTTPError` → `record_failed_run`, returns False.
  - `async pipeline_once(session_factory, notifier: TelegramNotifier, settings: Settings, now: datetime) -> int` — `ensure_canonical_events`, `match_unmatched` for each non-Pinnacle collector, `find_edges`, `record_new_alerts`, send each, mark `Alert.sent=True`; returns number sent. Send failure leaves `sent=False` and is logged.
  - `async main() -> None` — builds settings, engine, `httpx.AsyncClient(timeout=20)`; per collector two loops (near/far window per Global Constraints, jitter, backoff 60→600 s on failure); pipeline loop every 15 s; health check every 60 s. Entry point `python -m compbet.runner`. Logging to stdout.

- [ ] **Step 1: Write failing tests**

```python
def test_stale_detects_old_success(session)
def test_health_messages_only_on_change()
async def test_run_collector_once_failure_records_run(session_factory)  # fake collector raising CollectorError -> CollectorRun ok False, no OddsChange
async def test_pipeline_end_to_end(session_factory, respx_mock)          # fake snapshots for both bookmakers with an edge -> one Telegram POST, Alert.sent True; second call sends nothing
```

(`session_factory` fixture: file-based SQLite in tmp_path so async tasks share it.)

- [ ] **Step 2:** run → FAIL. **Step 3:** implement. **Step 4:** run → PASS.
- [ ] **Step 5: Commit** `feat: runner, pipeline and collector health alerts`

---

### Task 11: Manual matching CLI

**Files:**
- Create: `src/compbet/cli.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `candidates`, `confirm_match`, `reject_match` (Task 7).
- Produces: `main(argv: list[str] | None = None) -> int` via argparse, run as `python -m compbet.cli`:
  - `pending` — lists `pending` bookmaker events: id, bookmaker, start (Bratislava time), raw names, best candidate with confidence.
  - `candidates <bookmaker_event_id>` — top 5 events with score.
  - `confirm <bookmaker_event_id> <event_id> [--swapped]`
  - `reject <bookmaker_event_id>`

- [ ] **Step 1: Write failing tests** — `test_pending_lists_event(capsys, session_factory)`, `test_confirm_sets_manual(session_factory)` (status `manual`, alias rows exist), `test_reject(session_factory)`.
- [ ] **Step 2:** run → FAIL. **Step 3:** implement (`DATABASE_URL` from Settings; tests pass a session factory via a module-level override function `set_session_factory`). **Step 4:** run → PASS.
- [ ] **Step 5: Commit** `feat: CLI for manual event matching`

---

### Task 12: Docker Compose, backups, live smoke run

**Files:**
- Create: `Dockerfile`, `docker-compose.yml`, `docker/backup.sh`, `docker/entrypoint.sh`, `README.md`

**Interfaces:**
- Compose services: `db` (`postgres:16`, volume `pgdata`, healthcheck), `app` (build; entrypoint runs `alembic upgrade head` then `python -m compbet.runner`; `restart: unless-stopped`; `env_file: .env`), `backup` (`postgres:16`; `backup.sh` loops: `pg_dump -Fc` to `/backups/compbet-YYYYMMDD.dump` once per day, deletes files older than 14 days; with `--once` does a single dump and exits; bind mount `./backups`).
- `README.md` (Slovak): setup `.env`, creating the Telegram bot (BotFather) and finding chat id, `docker compose up -d`, logs, CLI usage via `docker compose exec app python -m compbet.cli pending`, restore from backup.

- [ ] **Step 1:** Write the files.
- [ ] **Step 2:** `docker compose up -d --build` → all three services `running`/`healthy` (`docker compose ps`).
- [ ] **Step 3:** After 5 min: `docker compose exec db psql -U compbet -c "select b.code, count(*), max(finished_at) from collector_run r join bookmaker b on b.id=r.bookmaker_id where ok group by 1"` → both `pinnacle` and `tipsport_sk` with recent runs; `select count(*) from odds_change` > 0; `python -m compbet.cli pending` runs.
- [ ] **Step 4:** Temporarily set `EDGE_THRESHOLD=-1` in `.env`, restart app → at least one Telegram message arrives; restore `0.03`.
- [ ] **Step 5:** `docker compose exec backup /backup.sh --once` → a `.dump` file appears in `./backups`.
- [ ] **Step 6: Commit** `feat: docker compose deployment with daily backups`
