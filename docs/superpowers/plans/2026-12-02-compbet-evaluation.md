# Alert Evaluation (CLV, results, who corrects) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** After each alerted match starts, compute CLV, the Niké / Pinnacle moves and a
"who corrected" verdict. After it ends, fetch the Niké result and the virtual 1-unit
profit. Show all of it on /stats, in the alert lists, and on the alert detail page.

**Architecture:**
- A new table `alert_eval` (1:1 with `alert`) is filled by `compbet/evaluation.py`.
  - The "close" part comes purely from the DB: `odds_change`, `collector_run`.
  - The "result" part comes from two Niké JSON endpoints, fetched through `NikeCollector`.
- A new asyncio loop in `runner.py` runs both parts every 5 min.
- The web reads `alert_eval` for the lists, the /stats aggregates and the detail page.

**Tech Stack:** Python 3.12, SQLAlchemy 2, Alembic, PostgreSQL 16 (tests use SQLite),
FastAPI + Jinja2 (no JS), httpx, pytest.

**Spec:** `docs/superpowers/specs/2026-12-02-compbet-evaluation-design.md` (Slovak). Read the
"Návrh" section and the "Upresnenia po kontrole návrhu" section: the latter overrides the former.

## Global Constraints

- Web has no JavaScript. Charts are server SVG (`compbet/web/chart.py`). UI copy is Slovak.
- Tests never call live Niké, Pinnacle or the running web. Niké result fixtures are in `tests/fixtures/nike/`:
  - `result_sport_events.json` (endpoint 1);
  - `result_extended.json` (endpoint 2, trimmed to markets 324, 363 and 389).
  - Both come from NHL Los Angeles – Vegas, `sportEventId` `1016365968`, box `bi-3-318-11`: 3:3 after regulation, LA won in overtime.
- Never print or commit `.env`, and never print the Telegram token.
- Queries must run on SQLite (tests) and on PostgreSQL. No `DISTINCT ON`. Pick "first per key" in Python.
- The Niké-side outcome is `detector.sk_outcome(Outcome(alert.outcome), be.swapped)`.
  - `alert.outcome` is the canonical (Pinnacle) outcome.
  - It is frozen into `alert_eval.sk_outcome` when the close part is computed.
- Pinnacle bookmaker event for a canonical event: the same choice as `web/queries._pinnacle_event`
  (Pinnacle code, `match_status` in auto/manual, newest `last_seen_at`, then highest `id`).
  - Move that helper or reuse it. Do not duplicate it.
- Fair odds: `fairodds.fair_odds(odds, settings.margin_method)` over `fairodds.REQUIRED_OUTCOMES[market_type]`.
  - Every odd must be present and > 1, otherwise the result is `None`.
- Constants (module-level in `compbet/evaluation.py`, not `.env`):
  - `CLOSE_DELAY = 5 min`: the close part is computed when `now >= event.start_time + CLOSE_DELAY`.
  - `CLOSE_AT = 1 min`: the closing value is the value in force at `start − CLOSE_AT`.
  - `NULL_FALLBACK = 60 min`: if that value is NULL, use the last non-NULL value, provided its validity ended ≥ `start − NULL_FALLBACK`. Otherwise `None`.
  - `FRESH_BEFORE = 15 min`, `FRESH_AFTER = 5 min`: a closing value counts only if that bookmaker has a `collector_run` with `ok=True` and `finished_at` in `[start − 15 min, start + 5 min]`.
  - `BOUNCE = 2 min`, `IGNORE_LAST = 5 min`: for `sk_first_move_at`, see Task 3.
  - `RESULT_AFTER = 3 h`, `RESULT_RETRY = 30 min`, `RESULT_GIVE_UP = 3 days`, `RESULTS_PER_RUN = 20`: timers count from `max(event.start_time, be.start_time)`.
  - `EVAL_INTERVAL = 300` s: the loop period.
  - Verdict thresholds: `NONE_BELOW = 0.25`, `SHARE = 0.6`, `DIVERGED_ABOVE = 1.25`.
- Formulas (natural log):
  - `gap0 = ln(sk_odds / fair_odds)`;
  - `sk_move = ln(sk_close / sk_odds)`;
  - `pin_move = ln(pin_fair_close / fair_odds)`;
  - `gap_close = ln(sk_close / pin_fair_close)`;
  - `clv = sk_odds / pin_fair_close − 1`;
  - `closed = gap0 − gap_close`.
- Verdict, in this order. If `gap0 <= 0` or any input is `None`, the verdict is `None`.
  1. `"diverged"` if `gap_close > gap0 · 1.25`.
  2. `"none"` if `closed < 0.25 · gap0`.
  3. With `n = −sk_move / closed` and `p = pin_move / closed`:
     - `"nike"` if `n ≥ 0.6`;
     - otherwise `"pinnacle"` if `p ≥ 0.6`;
     - otherwise `"both"`.
- Result mapping:
  - `winState`: `"Win"` → `win`, profit `sk_odds − 1`; `"Losing"` → `loss`, profit `−1`; `null` → `void`, profit `0`.
  - Any other `winState` → `unknown`, profit `None`, and log a warning.
  - Profit always uses `alert.sk_odds`.
- One virtual bet per key `(bookmaker_event_id, market_type, line, outcome)`: the first alert (lowest `id`) inside the filter.
  - Aggregates count it even when its CLV is `None`, and never fall back to a repeat alert.
  - Rows with `alert_eval.status == "unpaired"` are excluded from aggregates.
- ROI = profit / number of bets with result in `win|loss|void`.
  - "bez výsledku" = bets whose result is `unknown` or not yet set.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A Pinnacle tip vanishes shortly before kick-off** (NULL row), or the collector stopped earlier.
   - Expected: the NULL fallback applies within 60 min, the freshness check applies, and otherwise the UI shows "–". Nothing crashes.
   - Tests in Task 3.
2. **A swapped pairing** (Niké home = Pinnacle away).
   - Expected: `sk_close`, the first move and the result all use the Niké-side outcome; CLV uses the canonical one.
   - Tests in Tasks 3 and 5.
3. **The pairing was undone or changed after the alert** (`be.event_id != alert.event_id`).
   - Expected: `status="unpaired"`, no result fetch, excluded from aggregates.
   - Tests in Tasks 3, 5 and 7.
4. **A Niké network error, a 400, or an unfinished match** during result fetching.
   - Expected: the try is recorded and retried after 30 min, the loop keeps going, and the result becomes `unknown` after 3 days.
   - Tests in Task 5.
5. **Repeat alerts on one key, and muted alerts.**
   - Expected: the aggregates count only the first alert within the filter, and the muted checkbox changes which alert is first.
   - Tests in Task 7.

---

### Task 1: `AlertEval` model and migration 0003

**Files:**
- Modify: `src/compbet/db/models.py` (add class after `Alert`)
- Create: `migrations/versions/0003_alert_eval.py` (style of `0002_alert_muted_indexes.py`, `down_revision = "0002"`)
- Test: `tests/db/test_alert_eval.py`

**Interfaces:**
- Produces `AlertEval` (`__tablename__ = "alert_eval"`) with these columns:

| Column | Type | Constraints / meaning |
|---|---|---|
| `alert_id` | int | PK, FK `alert.id` |
| `status` | `String(20)` | `"closed"` \| `"unpaired"` \| `"no_data"` |
| `sk_outcome` | `String(30)` | nullable |
| `pin_fair_close` | `Numeric(8,3)` | nullable |
| `sk_close` | `Numeric(8,3)` | nullable |
| `clv` | Float | nullable |
| `sk_move` | Float | nullable |
| `pin_move` | Float | nullable |
| `gap_close` | Float | nullable |
| `verdict` | `String(20)` | nullable |
| `sk_first_move_at` | `UTCDateTime` | nullable |
| `closed_at` | `UTCDateTime` | not null |
| `result` | `String(10)` | nullable |
| `profit` | Float | nullable |
| `result_tries` | Integer | default 0, server_default "0" |
| `result_checked_at` | `UTCDateTime` | nullable |
| `settled_at` | `UTCDateTime` | nullable |

- Add the index `ix_alert_eval_result` on `(result, status)`.

- [ ] **Step 1: Write the failing test** `test_alert_eval_roundtrip(session)`:
  - create bookmaker, team, event, bookmaker_event and alert with the existing model constructors;
  - add `AlertEval(alert_id=a.id, status="closed", closed_at=NOW)`;
  - commit and re-read it;
  - assert `result_tries == 0`, `result is None`, and that `closed_at` equals NOW as tz-aware UTC.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/db/test_alert_eval.py -q`. Expected: ImportError / FAIL.
- [ ] **Step 3:** Implement the model and the migration (create_table + index; downgrade drops both).
- [ ] **Step 4:** Run the test. Expected: PASS. Then run `.venv/Scripts/python -m pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit `feat: alert_eval table`.

### Task 2: Pure evaluation math

**Files:**
- Create: `src/compbet/evaluation.py` (constants from Global Constraints + pure functions below)
- Test: `tests/test_evaluation_math.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Moves: clv: float | None; sk_move: float | None; pin_move: float | None; gap_close: float | None; verdict: str | None`
  - `def moves(sk_odds: Decimal, fair_odds: Decimal, sk_close: Decimal | None, pin_fair_close: Decimal | None) -> Moves`
    - `clv` needs only `pin_fair_close`, `sk_move` only `sk_close`, `pin_move` only `pin_fair_close`.
    - `gap_close` and `verdict` need both.
  - `def verdict(gap0: float, sk_move: float, pin_move: float, gap_close: float) -> str | None`
  - `def profit(result: str, sk_odds: Decimal) -> float | None`
  - `def result_from_win_state(win_state: object) -> str` (`"Win"`→`"win"`, `"Losing"`→`"loss"`, `None`→`"void"`, else `"unknown"`)

- [ ] **Step 1: Write failing tests** (use `pytest.approx`):

```python
def test_nike_caught_up():  # spec example: Niké 2.40→2.15, Pinnacle fair 2.14→2.12
    m = moves(D("2.40"), D("2.14"), D("2.15"), D("2.12"))
    assert m.clv == approx(2.40 / 2.12 - 1)
    assert m.sk_move == approx(log(2.15 / 2.40)) and m.pin_move == approx(log(2.12 / 2.14))
    assert m.gap_close == approx(log(2.15 / 2.12))
    assert m.verdict == "nike"

def test_pinnacle_caught_up():   # Niké 2.40 stays, Pinnacle 2.14 -> 2.38
    assert moves(D("2.40"), D("2.14"), D("2.40"), D("2.38")).verdict == "pinnacle"

def test_both():                 # Niké 2.40 -> 2.27, Pinnacle 2.14 -> 2.26 (each ~half)
    assert moves(D("2.40"), D("2.14"), D("2.27"), D("2.26")).verdict == "both"

def test_none_when_gap_persists():  # closed < 25 % of gap0
    assert moves(D("2.40"), D("2.14"), D("2.38"), D("2.15")).verdict == "none"

def test_diverged():             # gap_close > 1.25 * gap0
    assert moves(D("2.40"), D("2.14"), D("2.50"), D("2.05")).verdict == "diverged"

def test_missing_inputs():
    m = moves(D("2.40"), D("2.14"), None, D("2.12"))
    assert m.clv == approx(2.40 / 2.12 - 1) and m.sk_move is None and m.verdict is None
    m = moves(D("2.40"), D("2.14"), D("2.15"), None)
    assert m.clv is None and m.pin_move is None and m.sk_move == approx(log(2.15 / 2.40))

def test_non_positive_gap_has_no_verdict():
    assert moves(D("2.00"), D("2.10"), D("1.95"), D("2.05")).verdict is None

def test_verdict_boundaries():
    # closed exactly 25 % of gap0 -> not "none"; Niké share exactly 0.6 -> "nike"
    assert verdict(0.1, -0.015, 0.01, 0.075) != "none"
    assert verdict(0.1, -0.06, 0.04, 0.0) == "nike"
    assert verdict(0.1, -0.04, 0.06, 0.0) == "pinnacle"

def test_profit_and_win_state():
    assert profit("win", D("2.40")) == approx(1.40) and profit("loss", D("2.40")) == -1.0
    assert profit("void", D("2.40")) == 0.0 and profit("unknown", D("2.40")) is None
    assert [result_from_win_state(w) for w in ("Win", "Losing", None, "HalfWin")] == \
        ["win", "loss", "void", "unknown"]
```

- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/test_evaluation_math.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement. Compare against thresholds with a `1e-9` epsilon so the exact boundaries above hold.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit `feat: evaluation math (CLV, moves, verdict)`.

### Task 3: Close part from the DB

**Files:**
- Modify: `src/compbet/evaluation.py`
- Modify: `src/compbet/web/queries.py`. Move `_pinnacle_event` to `compbet/evaluation.py` as `pinnacle_event`, or into a shared module both import. Update its caller.
- Test: `tests/test_evaluation_close.py` (SQLite `session` fixture; build data with `storage.persist_snapshot` the way `tests/test_detector.py` does)

**Interfaces:**
- Consumes: `moves` (Task 2), `AlertEval` (Task 1).
- Produces:
  - `def closing_value(session, be_id: int, market: MarketKey, outcome: Outcome, start: datetime) -> Decimal | None`: the value in force at `start − CLOSE_AT`, with the NULL fallback.
  - `def fresh_at_start(session, bookmaker_id: int, start: datetime) -> bool`
  - `def pinnacle_fair_close(session, pin_be: BookmakerEvent, market: MarketKey, outcome: Outcome, start: datetime, method: str) -> Decimal | None`
  - `def sk_first_move_at(session, sk_be_id: int, market: MarketKey, sk_out: Outcome, after: datetime, start: datetime) -> datetime | None`
  - `def close_alerts(session, now: datetime, settings: Settings) -> int`
    - Creates an `AlertEval` for every alert whose event has `start_time + CLOSE_DELAY <= now` and which has no `AlertEval` yet.
    - Returns the number created and commits.
- Rules:
  - Status `"unpaired"` when `be.event_id != alert.event_id`. Only `closed_at` and `status` are set.
  - Status `"no_data"` when no Pinnacle bookmaker event exists. `sk_close` and `sk_first_move_at` are still filled.
  - Otherwise status `"closed"`.
  - A closing value whose bookmaker fails `fresh_at_start` is treated as `None`.
  - `sk_first_move_at`:
    - the first `odds_change` with `observed_at > after` and `< start − IGNORE_LAST` whose odds differ from the odds in force at `after`;
    - a NULL row counts only if within `BOUNCE` there is no later row back at the same odds.

- [ ] **Step 1: Write failing tests:**
  - `test_closing_value_last_before_start`: changes at start−30 min (2.10) and start−10 min (2.05) → `2.05`.
  - `test_closing_value_null_fallback_within_60min`:
    - 2.05 at start−50 min, NULL at start−20 min → `2.05`;
    - 2.05 at start−3 h, NULL at start−2 h → `None`.
  - `test_fresh_at_start`:
    - a run finished at start−10 min → True;
    - only at start−40 min → False;
    - a run with `ok=False` at start−5 min → False.
  - `test_close_alerts_computes_clv_and_verdict`:
    - Pinnacle 1X2 home/draw/away at the alert, then later prices whose fair home is lower;
    - Niké home drops from 2.40 to 2.15 after the alert; fresh runs for both bookmakers;
    - assert `status == "closed"`, `verdict == "nike"`, the `clv` value, and `sk_close == Decimal("2.15")`.
  - `test_close_alerts_waits_for_close_delay`:
    - `now = start + 4 min` → 0 created;
    - `start + 5 min` → 1 created; a second call → 0 (idempotent).
  - `test_close_alerts_swapped_uses_nike_side`:
    - `be.swapped = True`, alert outcome `home`;
    - `sk_close` comes from the Niké `away` history;
    - `alert_eval.sk_outcome == "away"`.
  - `test_close_alerts_unpaired`: set `be.event_id` to another event before the call → `status == "unpaired"` and `clv is None`.
  - `test_close_alerts_stale_pinnacle_gives_none`: no Pinnacle run in the window → `clv is None`, `verdict is None`, `status == "closed"`.
  - `test_sk_first_move_ignores_bounce_and_last_minutes`:
    - NULL at after+3 min and 2.40 again at after+4 min → ignored;
    - a change at start−2 min → ignored;
    - a real change to 2.30 at after+10 min → returned.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/test_evaluation_close.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement. Reuse `OddsChange` key filtering like `web/queries._history` (line `IS NULL` vs `=`).
- [ ] **Step 4:** Run the tests, then the full suite. Expected: PASS.
- [ ] **Step 5:** Commit `feat: compute closing line, moves and verdict per alert`.

### Task 4: Niké result fetch and parsing

**Files:**
- Modify: `src/compbet/collectors/nike.py`
- Test: `tests/collectors/test_nike_results.py`

**Interfaces:**
- Produces in `nike.py`:
  - `RESULT_MARKETS: dict[tuple[Sport, MarketType], str]`:
    - `(FOOTBALL, ONE_X_TWO): "361"`, `(FOOTBALL, TOTAL): "3675"`;
    - `(HOCKEY, ONE_X_TWO): "363"`, `(HOCKEY, MONEYLINE): "324"`;
    - `(TENNIS, MONEYLINE): "367"`.
  - `def result_tip(outcome: Outcome) -> str`: HOME/UNDER → `"49"`, DRAW → `"88"`, AWAY/OVER → `"50"`.
  - `def find_result(bets: list[dict], market_id: str, line: Decimal | None, tip: str) -> tuple[str, object] | None`
    - Returns `None` when the bet is missing (for totals: `Decimal(betParams[0]) == line`) or when `bettingState != "FINISHED"`.
    - Otherwise returns `("finished", winState)` of the selection whose `tip` matches. If that selection is missing, return `None`.
  - `async def NikeCollector.fetch_result_bets(self, client: httpx.AsyncClient, sport_event_id: str, needed: set[str]) -> list[dict]`
    1. GET `/boxes/sport-events` with `{"sportEventId": id}`.
    2. If any market id in `needed` is absent from its bets, then for each box whose `sportEventIds` contains the id, GET `/boxes/extended/sport-event-id` with `{"boxId": box, "hideCollapsedMarkets": "true", "sportEventId": id}`.
    3. Return the merged bets, de-duplicated by `betId` (reuse `merge_payloads`).
    - Uses `self._get` (pacing plus 401/403 retry). Raises `CollectorError` on failure.

- [ ] **Step 1: Write failing tests** (load the fixtures with `json.load`):
  - `test_find_result_regulation_draw`:
    - `find_result(ext_bets, "363", None, "88") == ("finished", "Win")`;
    - with tip `"49"` → `("finished", "Losing")`.
  - `test_find_result_moneyline_overtime`: `find_result(ext_bets, "324", None, "49") == ("finished", "Win")`.
  - `test_find_result_total_void_line`: market `"389"`, line `Decimal("1.0")`, tip `"50"` → `("finished", None)`.
  - `test_find_result_missing_or_unfinished`:
    - unknown market → `None`;
    - a copy of a bet with `bettingState = "RUNNING"` → `None`.
  - `test_result_tip_mapping`.
  - `test_fetch_result_bets_skips_extended_when_present`:
    - `httpx.MockTransport` returns the sport-events fixture;
    - with `needed={"363"}`, exactly 1 request is made.
  - `test_fetch_result_bets_fetches_extended`:
    - `needed={"324"}` → 2 requests, the second to `/boxes/extended/sport-event-id` with `boxId=bi-3-318-11`;
    - the result contains a 324 bet.
  - Use `NikeCollector(request_delay=0)`.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/collectors/test_nike_results.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit `feat: Niké result fetch and parsing`.

### Task 5: Settle results and the runner loop

**Files:**
- Modify: `src/compbet/evaluation.py`, `src/compbet/runner.py`
- Test: `tests/test_evaluation_results.py`, `tests/test_runner.py` (add one test)

**Interfaces:**
- Consumes:
  - `find_result`, `result_tip`, `RESULT_MARKETS`, `NikeCollector.fetch_result_bets` (Task 4);
  - `result_from_win_state`, `profit` (Task 2);
  - `close_alerts` (Task 3).
- Produces:
  - `FetchBets = Callable[[str, set[str]], Awaitable[list[dict]]]`
  - `async def settle_results(session, fetch: FetchBets, now: datetime) -> int` (number of evals that got a result). It:
    - selects `AlertEval` with `status in ("closed", "no_data")` and `result IS NULL`;
    - only for bookmaker code `nike_sk`;
    - only where `now ≥ max(event.start_time, be.start_time) + RESULT_AFTER`;
    - only where `result_checked_at` is NULL or `≤ now − RESULT_RETRY`;
    - groups by `bookmaker_event`, takes at most `RESULTS_PER_RUN` bookmaker events (oldest start first), and calls `fetch(be.external_id, needed_market_ids)` once per event;
    - for each eval:
      - found → set `result`, `profit` and `settled_at`;
      - not found → `result_tries += 1`;
      - always → `result_checked_at = now`;
    - on `CollectorError` for one event, records the try for its evals and continues;
    - first, sets `result = "unknown"` and `settled_at = now` on every pending eval with `now ≥ start + RESULT_GIVE_UP`, without fetching;
    - commits per event.
  - `async def evaluate_once(session_factory, collector: NikeCollector, client, lock: asyncio.Lock, settings, now) -> None`
    - Runs `close_alerts`, then `settle_results` with `fetch` bound to `collector.fetch_result_bets`.
    - The fetch is done under `lock`, the same lock as that collector's loops.
  - In `runner.main`, add `_evaluation_loop` (every `EVAL_INTERVAL` s; exceptions logged with `log.exception`, never raised).
    - It needs the Niké collector's `lock`: create the per-collector locks in a dict before building the tasks.

- [ ] **Step 1: Write failing tests** (fake `fetch` returning fixture bets; SQLite session):
  - `test_settle_win_loss_void`: three alerts on one Niké event (`external_id="1016365968"`, hockey):
    - 1X2 draw → `win`, profit `sk_odds − 1`;
    - moneyline away → `loss`, profit `−1`;
    - total 1.0 over → `void`, profit `0`.
    - `fetch` is called once.
  - `test_settle_swapped_uses_frozen_sk_outcome`: eval `sk_outcome="home"` while the alert outcome is `away` → the result is from tip `"49"`.
  - `test_settle_waits_three_hours_and_retries_after_30min`:
    - at start+2 h no fetch happens;
    - at start+3 h, `fetch` returns `[]` → `result_tries == 1`, result `None`;
    - at +3 h 10 min, no fetch;
    - at +3 h 31 min, a fetch happens.
  - `test_settle_gives_up_after_three_days`: at start+3 days → `result == "unknown"`, no fetch.
  - `test_settle_skips_unpaired_and_other_bookmakers`.
  - `test_settle_network_error_recorded`: `fetch` raises `CollectorError` → `result_tries == 1`, and the next event is still processed.
  - `test_settle_uses_later_start`: `be.start_time` 1 h after `event.start_time` → no fetch at `event.start + 3 h`.
  - In `tests/test_runner.py`: `test_evaluate_once_runs_close_and_settle`:
    - monkeypatch `close_alerts` and `settle_results`;
    - assert both are called once, and that an exception from `close_alerts` propagates out of `evaluate_once` (the loop catches it).
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/test_evaluation_results.py tests/test_runner.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests, then the full suite. Expected: PASS.
- [ ] **Step 5:** Commit `feat: settle alert results from Niké, evaluation loop`.

### Task 6: CLV and result in the alert lists

**Files:**
- Modify: `src/compbet/web/queries.py` (`AlertRow`, `alert_list`), `src/compbet/web/templates/alerts.html`
- Test: `tests/web/test_alerts.py`

**Interfaces:**
- Consumes: `AlertEval` (Task 1).
- Produces:
  - `AlertRow` gains `clv: float | None = None`, `result: str | None = None` and `profit: float | None = None`.
  - `alert_list` fills them from one `select(AlertEval).where(AlertEval.alert_id.in_(ids))`.

- [ ] **Step 1: Write failing tests:**
  - `test_alert_list_shows_clv_and_result`: an alert with an `AlertEval(clv=0.132, result="win", profit=1.4)`.
    - `/alerts?view=archive` contains `<th>CLV</th>` and `<th>Výsledok</th>`;
    - it contains `+13,2 %` and `výhra +1,40`.
  - `test_alert_list_without_eval_shows_dash`: in that row the CLV and Výsledok cells are `–`.
  - Result labels:
    - `loss` → `prehra −1,00`;
    - `void` → `vrátené`;
    - `unknown` → `–`.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/web/test_alerts.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
  - Add two columns after "Telegram" in the "Posledných 24 h" / archive table only. "Platí teraz" stays unchanged.
  - Add a `result_cell(r)` macro next to `now_cell`.
  - Format CLV with the existing `m.opt_pct(r.clv, true)` and profit with `num(2)`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit `feat: CLV and result columns in alert lists`.

### Task 7: Evaluation aggregates on /stats

**Files:**
- Modify: `src/compbet/web/stats.py`, `src/compbet/web/app.py` (`/stats` route), `src/compbet/web/templates/stats.html`
- Test: `tests/web/test_stats.py` (create it if absent; otherwise extend)

**Interfaces:**
- Consumes: `AlertEval` (Task 1).
- Produces in `stats.py`:
  - `EDGE_BUCKETS = (("< 5 %", None, 0.05), ("5–10 %", 0.05, 0.10), ("10–20 %", 0.10, 0.20), ("≥ 20 %", 0.20, None))`. The lower bound is inclusive.
  - `@dataclass class EvalGroup`:
    - `label: str`;
    - `bets: int`;
    - `settled: int` (win|loss|void);
    - `unresolved: int`;
    - `clv_avg: float | None`;
    - `clv_pos: float | None` (share of bets with CLV > 0, among bets with CLV);
    - `profit: float`;
    - `roi: float | None`;
    - `verdicts: dict[str, float]` (share per verdict among bets with a verdict);
    - `reaction_min: float | None` (median minutes from `alert.created_at` to `sk_first_move_at`).
  - `@dataclass class EvalPage: summary: EvalGroup; by_sport: list[EvalGroup]; by_league: list[EvalGroup]; by_market: list[EvalGroup]; by_edge: list[EvalGroup]`
  - `def evaluation(session, now: datetime, days: int, sport: str | None, show_muted: bool) -> EvalPage`
    - Filters: `alert.created_at ≥ now − days` (0 = all time), `event.sport`, and `muted` (excluded unless `show_muted`).
    - Keeps the first alert per key in Python (rows ordered by `alert.id`).
    - Drops `unpaired`.
    - Alerts without an `AlertEval` count as bets and as `unresolved`.
  - Groups:
    - leagues are labelled with `event.league` and sorted by `bets` descending;
    - markets use `web.queries.market_label`;
    - sports use `sport_label`.
- Route `/stats` accepts `days` (existing), `sport` (`""` = all) and `muted` (`"1"`).
- The old `alert_stats` table and the note "Vyhodnotenie … pribudne s druhou etapou" are removed. The league table replaces them.
  - Delete `alert_stats` / `StatRow` if nothing else uses them, and update their tests.

- [ ] **Step 1: Write failing tests** (`session` fixture for `evaluation()`, `client` for the page):
  - `test_first_alert_per_key_only`:
    - two alerts on one key: id1 with CLV 0.10 and win, id2 with CLV 0.20 and loss;
    - `summary.bets == 1`, `clv_avg == approx(0.10)`, `profit == approx(sk_odds1 − 1)`.
  - `test_muted_filter_changes_first`:
    - a muted alert first, then a loud one on the same key;
    - default → the loud one counts;
    - `show_muted=True` → the muted one.
  - `test_unpaired_excluded_and_missing_eval_unresolved`.
  - `test_roi_and_unresolved`:
    - win (odds 2.0), loss, void, unknown, none → `settled == 3`, `unresolved == 2`;
    - `profit == 0.0`, `roi == 0.0`.
  - `test_verdict_shares_and_reaction_median`:
    - verdicts nike, nike, pinnacle, None → `verdicts == {"nike": 2/3, "pinnacle": 1/3}`;
    - reactions 2, 4, 10 min → `reaction_min == 4`.
  - `test_edge_buckets`: edges 0.049, 0.05, 0.10, 0.25 → labels `< 5 %`, `5–10 %`, `10–20 %`, `≥ 20 %`.
  - `test_stats_page_renders`:
    - GET `/stats?days=0` contains `Priem. CLV`, `Kto koriguje`, `bez výsledku` and the league name;
    - with no data → `V tomto období nie sú žiadne upozornenia.`;
    - `<script` not in body.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/web/test_stats.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
  - Template:
    - filter row: period buttons (existing), a sport `<select>` and an "aj tiché" checkbox in a GET form;
    - summary card: Stávok, Vyhodnotené, Priem. CLV, CLV > 0, Zisk (`num(2)` + " j."), ROI, bez výsledku;
    - four tables with the columns Stávok · Priem. CLV · CLV > 0 · Zisk · ROI · Kto koriguje · Niké reaguje.
  - "Kto koriguje" text: `Niké x % · Pin y % · nikto z %`; all shares go into `title`.
  - "Niké reaguje": `~N min` or `–`.
  - Rows with `bets < 10` get `class="muted"`.
- [ ] **Step 4:** Run the tests, then the full suite. Expected: PASS.
- [ ] **Step 5:** Commit `feat: evaluation aggregates on statistics page`.

### Task 8: Alert detail breakdown and chart

**Files:**
- Modify:
  - `src/compbet/web/chart.py`;
  - `src/compbet/web/queries.py` (`AlertDetail`, `alert_detail`, new `_fair_history`);
  - `src/compbet/web/app.py` (pass markers);
  - `src/compbet/web/templates/alert_detail.html`.
- Test: `tests/web/test_chart.py` (extend or create), `tests/web/test_alerts.py`

**Interfaces:**
- Consumes: `AlertEval` (Task 1), `fairodds.fair_odds`, `REQUIRED_OUTCOMES`.
- Produces:
  - `chart.svg_lines(series, start, end, width=300, height=110, markers: Sequence[tuple[datetime, str]] = ())`
    - Each marker draws a dashed vertical `<line … stroke-dasharray="3,3">` at `x(t)` with its label in a `<text>` near the top.
    - Markers outside `[start, end]` are skipped.
  - `_fair_history(session, pin_be_id: int, market: MarketKey, outcome: Outcome, start, end, method: str) -> list[tuple[datetime, Decimal]]`
    - Merges `_history` of every outcome in `REQUIRED_OUTCOMES[market.type]`.
    - At each timestamp where all outcomes have a value, it emits `fair_odds(...)[index of outcome]`.
  - `AlertDetail` gains `evaluation: EvalView | None` and `markers: list[tuple[datetime, str]]`, with
    `@dataclass class EvalView`:
    - `sk_close`, `pin_fair_close` (`Decimal | None`);
    - `gap0` (float), `gap_close` (`float | None`), `clv`, `verdict`;
    - `nike_share: float | None` = `−sk_move / closed`;
    - `pin_share: float | None`;
    - `closed_share: float | None` = `closed / gap0`;
    - `reaction_min: int | None`;
    - `result`, `profit`;
    - `status`.
- Behaviour:
  - When the event has started:
    - the chart window is `[alert.created_at − 30 min, event.start_time + 1 min]`;
    - markers are `[(alert.created_at, "upozornenie"), (event.start_time, "začiatok")]`.
  - Otherwise the window stays the existing `[now − HISTORY, now]`, with the marker `(alert.created_at, "upozornenie")`.
  - The Pinnacle series is renamed `"Pinnacle férový"` and uses `_fair_history`. The card title `Vývoj kurzu … (2 h)` drops the "(2 h)" when started.
  - Breakdown card (only when `evaluation` exists and `status != "unpaired"`), Slovak copy:

    ```
    Pri upozornení   Niké 2,40   Pinnacle férový 2,14   rozdiel +12,1 %
    Pred začiatkom   Niké 2,15   Pinnacle férový 2,12   rozdiel  +1,4 %
    → Niké dobehlo (uzavrelo 88 % rozdielu, prvá zmena po 4 min) · CLV +13,2 % · Výsledok: výhra +1,40
    ```

    - Verdict labels:
      - nike → "Niké dobehlo";
      - pinnacle → "Pinnacle dobehol";
      - both → "Obaja";
      - none → "Nikto – rozdiel trval";
      - diverged → "Rozišli sa";
      - None → "–".
    - Missing values render as `–`.
    - `status == "unpaired"` → the line "Párovanie sa zmenilo – nevyhodnotené".

- [ ] **Step 1: Write failing tests:**
  - `test_svg_markers`: two markers inside the range → 2 elements with `stroke-dasharray`, and the label texts are present; a marker outside the range → not drawn.
  - `test_fair_history_steps`: Pinnacle 1X2 changes at t0 (all three) and t1 (home only) → two points; the home fair value at t1 equals `fair_odds([...])[0]`.
  - `test_detail_breakdown_rendered`: a started event with an `AlertEval` (verdict nike, clv 0.132, result win, profit 1.4) → the body contains `Niké dobehlo`, `Pred začiatkom`, `+13,2 %`, `výhra +1,40`, `začiatok` and `Pinnacle férový`.
  - `test_detail_unpaired_eval`: contains `Párovanie sa zmenilo`.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/web -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expected: PASS.
- [ ] **Step 5:** Commit `feat: evaluation breakdown and fair-odds chart on alert detail`.

### Task 9: Live verification (controller, no subagent)

- [ ] Rebuild with `docker compose up -d --build app web` and wait for `/healthz`.
- [ ] Check that `app` logs have no traceback after one `EVAL_INTERVAL`.
- [ ] Read-only SQL: count `alert_eval` by status, verdict and result. The existing alerts from 1–2 Dec must have close rows; results appear for matches older than 3 h.
- [ ] GET `/stats?days=0`, `/alerts?view=archive` and one `/a/<id>` of a finished alert with curl (`localhost:8080`). Expect HTTP 200 and the new labels present.
- [ ] Do not POST to the live server.
