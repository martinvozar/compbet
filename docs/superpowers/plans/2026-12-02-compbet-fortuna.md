# Fortuna Bookmaker + Admin-Ready Settings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add Fortuna (ifortuna.sk) as a second Slovak bookmaker, covering collection, matching, alerts, evaluation and web. Make every operational setting live-readable through one provider with admin metadata.

**Architecture:**
- `Settings` (pydantic) becomes a registry with ranges and admin metadata.
- `SettingsProvider.current()` is read at the start of every loop cycle.
- A new `FortunaCollector` follows the `NikeCollector` pattern. Matching and the detector are already multi-bookmaker.
- Result settlement becomes a per-bookmaker `ResultSource` (Niké, Fortuna).
- The web gains a bookmaker column and filter, plus a "Podľa stávkovky" stats table.

**Tech Stack:** Python 3.12, pydantic-settings, SQLAlchemy 2, PostgreSQL 16 (tests on SQLite), FastAPI + Jinja2 (no JS), httpx, pytest.

**Spec:** `docs/superpowers/specs/2026-12-02-compbet-fortuna-design.md` (Slovak). The section "Upresnenia po kontrole návrhu" overrides earlier text.

## Global Constraints

- Default values must not change behaviour. Every existing test must pass with unchanged expected values.
- Tests never call live APIs or the live web. Fortuna fixtures are in `tests/fixtures/fortuna/`:
  - `matches_{football,hockey,tennis}.json`: GET `/structure/api/v1_0/sport/{id}/matches`, 6 fixtures each.
  - `overview_{football,hockey,tennis}.json`: GET `/markets/api/v1_0/fixtures/markets/overview?fixtureIds=…`.
  - `fixture_markets_football.json`: GET `/markets/api/v1_0/fixture/{id}/markets`, trimmed to `ufo:mtyp:00-00` and `ufo:mtyp:00-0u`.
  - `result_tournaments_hockey.json`, `result_fixtures_nhl.json` and `result_fixtures_football.json`: the result endpoints for 2026-12-01.
- Fortuna API:
  - host `https://api.ifortuna.sk/offer`;
  - headers: browser `User-Agent`, `Accept: application/json`, `Origin: https://www.ifortuna.sk`, `Referer: https://www.ifortuna.sk/`;
  - sports: football `ufo:sprt:00`, hockey `ufo:sprt:0w`, tennis `ufo:sprt:0x`;
  - paging: `timeFilter=all&pageSize=500&page=N` (0-based; `pagingInfo.hasNext`);
  - `startDatetime` is milliseconds since the epoch (UTC);
  - skip `kind == "LIVE"`.
- Fortuna markets:

| Sport | `marketTypeId` | Our market | Notes |
|---|---|---|---|
| football | `ufo:mtyp:00-00` | ONE_X_TWO | |
| football | `ufo:mtyp:00-0u` | TOTAL | detail endpoint only; one market per line; outcomes "Menej ako X"/"Viac ako X"; line from `specifiers` if present, else parsed from the market `name` "Počet gólov X"; skip quarter lines |
| hockey | `ufo:mtyp:0w-00` | ONE_X_TWO | |
| hockey | `ufo:mtyp:0w-0d` | MONEYLINE | |
| tennis | `ufo:mtyp:0x-01` | MONEYLINE | |

  - Outcome `name`: `"1"` → HOME, `"0"` → DRAW, `"2"` → AWAY.
  - If any outcome of a market has `displayType != "OPEN"` or odds ≤ 1, the whole market is dropped.
- Match URL: `https://www.ifortuna.sk/stavkovanie/{sportSeoName}/{categorySeoName}/{tournamentSeoName}/{seoName}`, using the fixture's own fields.
- Bookmaker code `fortuna_sk`, name `Fortuna`. Add `FORTUNA_SK = "fortuna_sk"` next to `NIKE_SK` in `db/models.py`.
- Football totals: the detail endpoint is called **only for fixtures with `start ≤ now + fortuna_totals_window_hours`** (default 2, 0 = off), with **no cache**, in **both** near and far fetches.
  - Ruling against spec text: a far snapshot without totals would write NULL rows over the near loop's totals.
- Result settlement for Fortuna:
  - tournaments come from `result/api/v1_0/sport/{id}/tournaments?date=D&overviewMarkets=false`;
  - fixtures from `result/api/v1_0/tournament/{tid}/fixtures?date=D&overviewMarkets=true`;
  - a tournament is picked by `name == bookmaker_event.league_raw`;
  - D = the Europe/Bratislava date of the event start; if not found, also try D+1;
  - outcome `result`: `WINNING` → win, `LOSING` → loss, anything else → unknown with a warning log;
  - football total from `score`: sum > line → over wins, < line → under wins, == line → void;
  - a fixture with non-null `note` → `unknown` for totals;
  - fixture or tournament not found → no result yet (try recorded), plus a warning log.
- Verdict key `"nike"` stays in the DB and means "Slovak bookmaker". UI text:
  - detail: `"{bookmaker} dobehla"` (e.g. "Fortuna dobehla", "Niké dobehla");
  - stats "Kto koriguje" cell: `SK x % · Pin y % · nikto z %`, with title text `SK = stávkovka`.
- Live settings changes take effect at the next cycle of each loop. Jitter constants stay in code.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A Fortuna outage or bad JSON.**
   - Expected: only the Fortuna loops back off. Niké collection, the pipeline and evaluation continue.
   - Test in Task 5.
2. **Near and far loop disagreement on totals.**
   - Expected: a fixture inside the totals window has totals in both fetches, so no NULL flip-flop.
   - Test in Task 5.
3. **A setting changed while running.**
   - Expected: `fortuna_enabled=False` skips the next Fortuna cycle without a restart, and a changed `near_window_hours` is used at the next cycle.
   - Tests in Task 3.
4. **Suspended Fortuna outcomes, or odds ≤ 1.**
   - Expected: that market is dropped and the rest of the event is kept.
   - Test in Task 4.
5. **A Fortuna result that cannot be found** (tournament name mismatch, wrong date).
   - Expected: the try is recorded with a warning, D+1 is tried, and the result becomes unknown after the give-up time.
   - Test in Task 6.

---

### Task 1: Settings registry, admin metadata, provider

**Files:**
- Modify: `src/compbet/config.py`, `.env.example` (new keys commented out, no secrets)
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - Every operational `Settings` field becomes `Field(default, ge=…, le=…, description="<Slovak text>", json_schema_extra={"group": "zber"|"detektor"|"vyhodnotenie", "unit": "h"|"min"|"s"|"%"|"", "admin": True})`.
    - Non-admin fields carry `json_schema_extra={"admin": False}`: `database_url`, `telegram_bot_token`, `telegram_chat_id`, `pinnacle_api_key`, `web_base_url`.
    - `edge_threshold_by_sport` is `admin: False` for now.
  - New fields, exactly the spec's tables:
    - existing-field ranges;
    - evaluation fields `eval_*` and `verdict_*`, with defaults equal to today's constants in `evaluation.py`;
    - `nike_enabled: bool = True`, `fortuna_enabled: bool = True`;
    - `fortuna_totals_window_hours: int = 2` (0–24);
    - `fortuna_request_delay_seconds: float = 0.25` (0–5).
  - A `model_validator(mode="after")` that raises `ValueError` unless `near_window_hours < far_window_hours` and `eval_fresh_after_minutes <= eval_close_delay_minutes`.
  - `@dataclass(frozen=True) class AdminField: name: str; group: str; unit: str; description: str; type: str; minimum: float | None; maximum: float | None; default: object; value: object`
  - `def admin_fields(settings: Settings) -> list[AdminField]`: only `admin: True` fields, in declaration order. `type` is `"bool"|"int"|"float"|"str"`, and `margin_method` is `"str"`.
  - `class SettingsProvider: __init__(self, base: Settings); current(self) -> Settings; apply(self, overrides: dict[str, object]) -> None`.
    - `apply` validates through `Settings.model_validate({**base.model_dump(), **overrides})`.
    - It rejects unknown keys and keys whose `admin` is False with `ValueError`.
    - On success, later `current()` calls return the new object.

- [ ] **Step 1: Write failing tests:**
  - `test_defaults_unchanged`: today's defaults (`edge_threshold == 0.03`, `near_window_hours == 6`, …) plus the new defaults:
    - `eval_close_delay_minutes == 5`, `verdict_share == 0.6`;
    - `fortuna_totals_window_hours == 2`, `fortuna_enabled is True`.
  - `test_ranges_enforced`:
    - `near_interval_seconds=5` → `ValidationError`;
    - `fortuna_totals_window_hours=25` → `ValidationError`.
  - `test_cross_field_validation`:
    - `near_window_hours=48, far_window_hours=48` → `ValueError`;
    - `eval_fresh_after_minutes=10, eval_close_delay_minutes=5` → `ValueError`.
  - `test_admin_fields_excludes_secrets`:
    - names include `edge_threshold`, `fortuna_enabled` and `eval_result_after_hours`;
    - names exclude `database_url` and `telegram_bot_token`;
    - each entry has a non-empty Slovak `description` and a `group` in the three groups;
    - for `near_window_hours`: `minimum == 1`, `maximum == 24`.
  - `test_provider_apply`:
    - `p.apply({"edge_threshold": 0.05})` → `p.current().edge_threshold == 0.05`;
    - `apply({"database_url": "x"})` → `ValueError`;
    - `apply({"edge_threshold": 5})` → `ValueError`, and `current()` is unchanged.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/test_config.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expected: all pass.
- [ ] **Step 5:** Commit `feat: settings registry with admin metadata and provider`.

### Task 2: Evaluation constants become settings

**Files:**
- Modify: `src/compbet/evaluation.py` and its callers (`runner.py`, web modules that call `verdict`/`moves`, if any)
- Test: `tests/test_evaluation_*.py` (existing tests keep their expectations; add 2 new ones)

**Interfaces:**
- Consumes: the `eval_*` and `verdict_*` fields (Task 1).
- Produces:
  - Module constants `CLOSE_DELAY` … `DIVERGED_ABOVE` and `EVAL_INTERVAL` are removed. `_RUN_MAX`, `_EPS`, `PAIRED` and the precision constants stay.
  - `verdict(gap0, sk_move, pin_move, gap_close, *, none_below=0.25, share=0.6, diverged_above=1.25)`.
  - `moves(..., *, none_below=0.25, share=0.6, diverged_above=1.25)`.
  - `close_alerts(session, now, settings)` and `settle_results(session, fetch, now, settings)` read every duration from `settings` (`timedelta(minutes=settings.eval_close_delay_minutes)`, …) and pass the verdict thresholds from `settings`.
    - The `settings` parameter is added if missing.
  - Helpers that took the constants implicitly (`closing_value`, `fresh_at_start`, `sk_first_move_at`) take the needed durations as keyword args with today's defaults.

- [ ] **Step 1: Write failing tests:**
  - `test_close_delay_from_settings`: with `eval_close_delay_minutes=10`, `close_alerts` at start+6 min creates 0 rows, and at start+10 min creates 1.
  - `test_verdict_thresholds_from_settings`: `verdict_share=0.9` turns a case that was `"nike"` with share 0.7 into `"both"` through `close_alerts`.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement. Update existing tests only where a call signature now needs `settings` (build it with `Settings(_env_file=None, database_url="sqlite://")`). Keep every expected value.
- [ ] **Step 4:** Run the full suite. Expected: all pass.
- [ ] **Step 5:** Commit `refactor: evaluation timings and verdict thresholds from settings`.

### Task 3: Live settings in runner loops and web

**Files:**
- Modify: `src/compbet/runner.py`, `src/compbet/health.py`, `src/compbet/web/app.py`
- Test: `tests/test_runner.py`, `tests/test_health.py`, `tests/web/conftest.py` (if the app factory signature changes)

**Interfaces:**
- Consumes: `SettingsProvider` (Task 1).
- Produces:
  - `_collector_loop(collector, kind: Literal["near", "far"], lock, session_factory, client, provider)`. Each cycle reads:
    - `provider.current()` for `window_hours` (`near_window_hours` / `far_window_hours`);
    - the interval (`near_interval_seconds` / `far_interval_seconds`);
    - `enabled = getattr(settings, f"{code_prefix}_enabled", True)`, where the prefix is the collector code without `_sk`: `nike`, `fortuna`; Pinnacle is always enabled.
    - A disabled collector skips the run, sleeps the interval, and checks again.
  - `pipeline_once(session_factory, notifier, settings, now)` keeps its signature. `_pipeline_loop(…, provider)` passes `provider.current()` each cycle. The same applies to `_evaluation_loop` (`eval_interval_seconds` and settings per cycle).
  - `HealthTracker(names)`: `transitions(stale, stale_minutes)` takes the minutes per call. `_health_loop` reads `stale_minutes` each check.
  - `main()` builds `provider = SettingsProvider(Settings())`.
  - Web: `create_app(session_factory, settings_or_provider)` accepts a `SettingsProvider` (a plain `Settings` is wrapped for backward compatibility). Each request handler uses `provider.current()`. `app.state.settings_provider` is set for a future admin page.
- One-line approach: add a test hook so loops can run one cycle, e.g. a `cycles: int | None = None` parameter, or a monkeypatched `asyncio.sleep` that raises after N calls. This is the implementer's choice.

- [ ] **Step 1: Write failing tests:**
  - `test_collector_loop_reads_window_each_cycle`:
    - a fake collector records `window_hours`;
    - the provider changes `near_window_hours` between cycle 1 and 2;
    - the recorded windows are `[6, 3]`.
  - `test_disabled_collector_skipped`: `fortuna_enabled=False` → the fake collector `fetch` is not called; `apply({"fortuna_enabled": True})` → called on the next cycle.
  - `test_health_tracker_minutes_per_call`: same transitions as before, with minutes passed per call (update existing health tests).
  - `test_web_uses_provider`: create the app with a provider, `apply({"high_odds_cutoff": 20})` → an alert detail page renders the "nad 20" text where it used to say 10. Alternatively assert through `app.state.settings_provider.current()`.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expected: all pass.
- [ ] **Step 5:** Commit `feat: loops and web read settings each cycle via provider`.

### Task 4: Fortuna parsing (pure)

**Files:**
- Create: `src/compbet/collectors/fortuna.py` (constants + pure parsing)
- Modify: `src/compbet/db/models.py` (`FORTUNA_SK`)
- Test: `tests/collectors/test_fortuna_parse.py`

**Interfaces:**
- Produces in `fortuna.py`:
  - `API_ROOT = "https://api.ifortuna.sk/offer"`, `HEADERS`, `SPORT_IDS = {FOOTBALL: "ufo:sprt:00", HOCKEY: "ufo:sprt:0w", TENNIS: "ufo:sprt:0x"}`;
  - `MARKETS: dict[Sport, dict[str, MarketType]]`, per the Global Constraints table, without football TOTAL (detail only);
  - `TOTAL_MARKET = "ufo:mtyp:00-0u"`.
  - `def parse_fixtures(payload: dict, now: datetime, window_hours: int) -> list[Fixture]`
    - `@dataclass(frozen=True) class Fixture: id: str; sport: Sport; league: str; home: str; away: str; start: datetime; url: str`
    - Keeps PREMATCH fixtures with `now < start ≤ now + window`, two participants HOME/AWAY, and a tournament name from `payload["tournaments"]` (fallback `""`).
  - `def parse_overview(markets: list[dict], sport: Sport) -> tuple[Quote, ...]`: one fixture's overview markets → quotes.
  - `def parse_totals(markets: list[dict]) -> tuple[Quote, ...]`: one fixture's detail markets → football TOTAL quotes. Quarter lines are skipped, and a market with suspended or invalid outcomes is skipped.
  - `def to_event(fx: Fixture, quotes: tuple[Quote, ...]) -> ScrapedEvent | None`: `None` when there are no quotes.

- [ ] **Step 1: Write failing tests** (fixtures loaded with `json.load(open(…, encoding="utf-8"))`):
  - `test_parse_fixtures_football`:
    - with `now` = 1 h before the earliest fixture and `window_hours=48`, all 6 fixtures are kept, each with home/away from participant types;
    - the league equals its tournament `name` ("1. Slovensko" for `ufo:mtch:1ya-06f`, Komárno – Banská Bystrica);
    - its url is `https://www.ifortuna.sk/stavkovanie/futbal/slovensko-6/1-slovensko-2/komarno-banska-bystrica`;
    - `start` is tz-aware UTC from the ms value.
  - `test_parse_fixtures_window_and_live`: `window_hours=1` keeps only fixtures within 1 h; tennis `LIVE` fixtures are dropped.
  - `test_parse_overview_1x2_and_moneyline`:
    - football `ufo:mtch:1ya-06f` → ONE_X_TWO with 3 quotes whose decimal odds come from the fixture file;
    - hockey → ONE_X_TWO and MONEYLINE;
    - tennis → only MONEYLINE from `ufo:mtyp:0x-01` (not `0x-3t`).
  - `test_parse_overview_suspended_market_dropped`: set one outcome's `displayType` to `"SUSPENDED"` in a deep copy → that market is absent and the other market is still present.
  - `test_parse_totals_lines`:
    - from `fixture_markets_football.json`, lines include 2.5 and 3.5 with OVER and UNDER;
    - integer lines (2, 3) are kept;
    - no quarter lines.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/collectors/test_fortuna_parse.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit `feat: Fortuna offer parsing`.

### Task 5: Fortuna HTTP collector and runner registration

**Files:**
- Modify: `src/compbet/collectors/fortuna.py` (class), `src/compbet/runner.py` (registration)
- Test: `tests/collectors/test_fortuna_collector.py`, `tests/test_runner.py`

**Interfaces:**
- Consumes: Task 4 functions, `SettingsProvider` (Task 1), the runner loop shape (Task 3).
- Produces: `class FortunaCollector` with `code = "fortuna_sk"` and `name = "Fortuna"`.
  - `__init__(self, provider: SettingsProvider, sleep=asyncio.sleep)`.
  - `async def fetch(self, client, now, window_hours) -> list[ScrapedEvent]`:
    1. per sport, page through `matches`;
    2. `parse_fixtures`;
    3. overview in batches of `OVERVIEW_BATCH = 40` ids;
    4. for football fixtures with `start ≤ now + totals_window`, where `totals_window = provider.current().fortuna_totals_window_hours` (0 → none), GET the detail and `parse_totals`;
    5. return `to_event` results.
  - Requests are sequential, at least `provider.current().fortuna_request_delay_seconds` apart (pacing as in `NikeCollector._pace`).
  - Any `httpx.HTTPError`, non-JSON or unexpected shape → `CollectorError`.
  - In `runner.main`, register `FortunaCollector(provider)` with near and far loops and its own lock, exactly like Niké. `ensure_bookmaker(session, "fortuna_sk", "Fortuna")` at startup.

- [ ] **Step 1: Write failing tests** (`httpx.MockTransport` serving the fixtures by path; `sleep` stubbed):
  - `test_fetch_builds_events_all_sports`:
    - events for football, hockey and tennis;
    - football events in the totals window carry TOTAL quotes and others do not;
    - the request count equals pages + overview batches + detail calls.
  - `test_totals_window_zero_means_no_detail_calls`.
  - `test_far_fetch_includes_totals_for_fixtures_in_totals_window`: `window_hours=48` → a fixture 1 h ahead has TOTAL quotes (Review Focus 2).
  - `test_paging_follows_has_next`: the first page has `hasNext: true` → `page=1` is requested.
  - `test_http_error_raises_collector_error`: a 500 response → `CollectorError`; invalid JSON → `CollectorError`.
  - `tests/test_runner.py::test_fortuna_failure_does_not_stop_nike`:
    - two fake collectors in the loop setup, where the Fortuna fake raises `CollectorError`;
    - the Niké fake keeps being called on its cycles (Review Focus 1).
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expected: all pass.
- [ ] **Step 5:** Commit `feat: Fortuna collector`.

### Task 6: Per-bookmaker result sources (Niké + Fortuna)

**Files:**
- Modify: `src/compbet/evaluation.py`, `src/compbet/runner.py`, `src/compbet/collectors/fortuna.py` (result fetch + parse)
- Test: `tests/test_evaluation_results.py` (existing Niké tests keep passing), new `tests/test_fortuna_results.py`

**Interfaces:**
- Consumes: today's `settle_results` structure (timers, try recording, commit before fetch, error isolation); `find_result`/`result_tip`/`RESULT_MARKETS` for Niké.
- Produces:
  - `class ResultSource(Protocol)`:
    - `bookmaker_code: str`;
    - `async def results(self, pending: list[PendingResult]) -> dict[int, str | None]`. It maps `alert_id` to `win|loss|void|unknown`, or None when nothing is known yet.
  - `@dataclass(frozen=True) class PendingResult`:
    - `alert_id: int`, `be_id: int`, `external_id: str`;
    - `sport: Sport`, `market_type: MarketType`, `line: Decimal | None`;
    - `sk_outcome: Outcome`, `league: str`, `start: datetime`.
    - `start` = `max(event.start_time, be.start_time)`.
  - `settle_results(session, sources: dict[str, ResultSource], now, settings) -> int`:
    - groups pending evaluations by bookmaker code;
    - skips codes without a source; those still reach the give-up path after `eval_result_give_up_days`, so they end as `unknown`;
    - calls `source.results(group)` once per bookmaker event, keeping today's per-event loop, commit-before-await and try recording;
    - computes profit as today.
  - `NikeResultSource(collector, client, lock)` wraps today's Niké logic unchanged in behaviour.
  - `FortunaResultSource(collector, client, lock)` follows the Global Constraints result rules:
    - it caches tournament lists per (sport, date) and fixture lists per (tournament, date) within one `results` call;
    - its requests go through the Fortuna collector's pacing and lock.
  - In `fortuna.py`: `def settle_fortuna(fixture: dict, markets: list[dict], p: PendingResult) -> str | None`, a pure mapping used by the source.
  - `evaluate_once` builds `sources = {"nike_sk": …, "fortuna_sk": …}` from enabled collectors.

- [ ] **Step 1: Write failing tests:**
  - `test_settle_fortuna_1x2_from_result`:
    - from `result_fixtures_nhl.json`, Pittsburgh–Columbus (`ufo:mtch:1y6-014`, 3:5);
    - 1X2 AWAY → win; HOME → loss; DRAW → loss.
  - `test_settle_fortuna_total_from_score`:
    - football fixture with score H:A from `result_fixtures_football.json`;
    - line `H+A−0.5` OVER → win, UNDER → loss;
    - line `H+A` → void.
  - `test_settle_fortuna_total_with_note_unknown`: set `note = "po predĺžení"` in a copy → unknown.
  - `test_settle_fortuna_unknown_result_value`: `result = "CANCELLED"` → unknown, and a warning is logged (caplog).
  - `test_fortuna_source_tries_next_day_and_logs_missing`:
    - the tournament is absent on D and present on D+1 → found;
    - absent on both → None, plus a warning (Review Focus 5).
  - `test_settle_results_dispatches_by_bookmaker`:
    - fake sources for `nike_sk` and `fortuna_sk` → each gets only its own pending results;
    - a bookmaker without a source is never called and gives up after `eval_result_give_up_days`.
  - The existing Niké settle tests are adapted only to pass `sources` / `settings`, with the same expectations.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expected: all pass.
- [ ] **Step 5:** Commit `feat: per-bookmaker result sources, Fortuna results`.

### Task 7: Web — bookmaker column, filters, stats by bookmaker, labels

**Files:**
- Modify:
  - `src/compbet/web/queries.py` (`AlertRow.bookmaker`, `alert_list`/`alert_count` `bookmaker` filter);
  - `src/compbet/web/stats.py` (`bookmaker` filter, `by_bookmaker` group);
  - `src/compbet/web/app.py` (query params);
  - templates `alerts.html`, `stats.html`, `alert_detail.html`.
- Test: `tests/web/test_alerts.py`, `tests/web/test_stats.py`

**Interfaces:**
- Produces:
  - `AlertRow.bookmaker: str` (bookmaker name).
  - `alert_list(..., bookmaker: str | None = None)` and the same for `alert_count`, filtering by `Bookmaker.code`.
  - `/alerts?bookmaker=fortuna_sk`. The filter `<select>` lists the non-Pinnacle bookmakers from the DB.
  - `stats.evaluation(..., bookmaker: str | None = None)`. `EvalPage.by_bookmaker: list[EvalGroup]`, labelled with the bookmaker name and placed before `by_sport` in the template, under the heading "Podľa stávkovky".
  - Template text: in the match cell, the meta line becomes `{{ r.bookmaker }} · {{ r.sport }} · {{ r.league }}`.
  - The detail verdict label for `nike` is `"{{ d.bookmaker }} dobehla"`.
  - The stats "Kto koriguje" cell reads `SK x % · Pin y % · nikto z %`, with `title` starting `SK = stávkovka`.

- [ ] **Step 1: Write failing tests:**
  - `test_alert_list_shows_bookmaker_and_filters`:
    - two alerts, Niké and Fortuna;
    - `/alerts?view=archive` shows "Niké ·" and "Fortuna ·";
    - `?bookmaker=fortuna_sk` hides the Niké one.
  - `test_stats_by_bookmaker`: evaluations for both → `by_bookmaker` labels `["Fortuna", "Niké"]` (sorted by bets descending, then name) with correct counts; the page contains "Podľa stávkovky".
  - `test_stats_bookmaker_filter`: `bookmaker="fortuna_sk"` → summary counts only the Fortuna bets.
  - `test_detail_verdict_label_uses_bookmaker`: a Fortuna alert with verdict `nike` → "Fortuna dobehla".
  - Update the existing assertion that expects "Niké dobehlo" to "Niké dobehla". Update the existing "Kto koriguje" text assertions to the `SK` form.
- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite. Expected: all pass.
- [ ] **Step 5:** Commit `feat: bookmaker column, filters and stats by bookmaker`.

### Task 8: Live verification (controller, no subagent)

- [ ] Run `docker compose up -d --build app web` and wait for `/healthz`.
- [ ] Within ~10 min, `collector_run` has successful `fortuna_sk` rows. Read-only SQL: Fortuna `bookmaker_event` count by sport, and `match_status` distribution.
- [ ] Check the `app` logs for no traceback, and for no HTTP 400 from overview batches. If there are any, lower `OVERVIEW_BATCH`.
- [ ] Spot-check one Fortuna football event within 2 h that has TOTAL rows in `odds_change`.
- [ ] Spot-check one Fortuna hockey event that went to overtime (score tie in regulation): its 1X2 result is draw-winning, confirming regulation time. If none exists yet, note it as pending.
- [ ] Request `/alerts`, `/stats?days=0` and `/matching?view=pending`, expecting 200 with Fortuna visible.
- [ ] Do not POST to the live server.
