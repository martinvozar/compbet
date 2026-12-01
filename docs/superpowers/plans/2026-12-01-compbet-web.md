# compbet – Web Dashboard & High-Odds Rule Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A LAN-only web app (mobile alert detail + PC tabs for alerts, matching, collector status, stats), a Telegram link to the detail page, and a new alert rule for odds > 10 with a relaxed Pinnacle-margin limit during sharp Pinnacle moves.

**Architecture:** New package `compbet.web` (FastAPI, server-rendered Jinja2 templates, **no JavaScript**: auto-refresh via `<meta http-equiv="refresh">`, chart as server-generated inline SVG, actions via HTML `<form method="post">` + redirect). Read logic lives in `compbet/web/queries.py` (pure functions over a `Session`, unit-tested on SQLite); routes in `compbet/web/app.py` are thin. The detector gains "sharp move" + "muted" logic that the web detail reuses. A new `web` Docker Compose service runs uvicorn from the same image.

**Tech Stack:** existing (Python 3.12, SQLAlchemy 2, Alembic, PostgreSQL 16, pytest) + `fastapi`, `uvicorn`, `jinja2`, `python-multipart`; tests use `fastapi.testclient.TestClient` (httpx already installed).

**Spec:** [docs/superpowers/specs/2026-12-01-compbet-web-design.md](../specs/2026-12-01-compbet-web-design.md) (Slovak). Milestone-1 spec/plan for context: `docs/superpowers/specs/2026-11-30-compbet-design.md`, `docs/superpowers/plans/2026-11-30-compbet-milestone1.md`.

## Global Constraints

- Never delete data. The only web write paths are `confirm_match` and `reject_match` from `compbet.matching.matcher` (reject deletes only that pairing's learned aliases; odds and alerts stay).
- All datetimes aware UTC in code/DB; displayed in `Europe/Bratislava`.
- Display numbers with Slovak decimal comma, half-up rounding (odds 2 places, percent 1 place) – reuse one formatting module (`compbet/fmt.py`, Task 3).
- UI copy in Slovak.
- Margin of a market = `Σ(1/odds) − 1` (`compbet.fairodds.overround`). Fair odds from Pinnacle via `fair_odds(odds, settings.margin_method)`; edge = `sk_odds / fair − 1`.
- Outcomes in `alert`/`Edge` are canonical (Pinnacle) orientation; the SK side uses the swapped outcome when `bookmaker_event.swapped` (HOME↔AWAY).
- New settings (all overridable via `.env`): `high_odds_cutoff=10.0`, `high_odds_edge=0.10`, `move_drop=0.05`, `move_window_minutes=15`, `max_overround_move=0.12`, `web_base_url=""`.
- Web is LAN-only, no auth, port `8080` published on all interfaces. Telegram token must never reach templates, responses or logs.
- Collection/detection has priority: the web is a separate process and must not hold write transactions except for the two matching actions.

## Review Focus

1. Alert whose SK or Pinnacle quote is now missing / NULL (market suspended) → detail page shows "kurz nedostupný" for that cell, no edge verdict, HTTP 200. (Task 5)
2. Pairing rejected or re-matched after the alert → detail shows the alert-time snapshot plus "Párovanie zrušené" banner, never live numbers from the wrong event. (Task 5)
3. Swapped pairing (SK home = Pinnacle away) → detail, markets page and sharp-move/SK-unchanged checks all use the swapped SK outcome. (Task 2, Task 5)
4. Event already started → detail shows "Zápas už začal", no "oplatí sa" verdict. (Task 5)
5. Unknown ids (`/a/999`, POST reject for missing bookmaker event, confirm with foreign-sport event) → 404 / 400 page, never 500. (Task 5, Task 6)

---

## File Structure

```
src/compbet/
  config.py                 # + 6 settings (Task 1)
  db/models.py              # Alert.muted, Alert.pin_overround, indexes (Task 1)
  detector.py               # sharp move, muted, relaxed overround (Task 2)
  fmt.py                    # NEW shared Slovak formatting (Task 3)
  notify/telegram.py        # uses fmt, link + new lines (Task 3)
  runner.py                 # skip muted, pass link (Task 3)
  web/__init__.py           # NEW
  web/app.py                # NEW FastAPI app + routes (Tasks 4–7)
  web/queries.py            # NEW read models (Tasks 4–7)
  web/chart.py              # NEW SVG polyline helper (Task 5)
  web/templates/*.html      # NEW (Tasks 4–7)
migrations/versions/0002_alert_muted_indexes.py   # NEW (Task 1)
docker-compose.yml, README.md, pyproject.toml      # (Task 4)
tests/web/test_*.py                                # NEW
```

---

### Task 1: Settings, Alert columns, migration 0002

**Files:**
- Modify: `src/compbet/config.py`, `src/compbet/db/models.py`
- Create: `migrations/versions/0002_alert_muted_indexes.py`
- Test: `tests/test_config.py`, `tests/db/test_models.py`

**Interfaces:**
- Produces: `Settings.high_odds_cutoff: float = 10.0`, `high_odds_edge: float = 0.10`, `move_drop: float = 0.05`, `move_window_minutes: int = 15`, `max_overround_move: float = 0.12`, `web_base_url: str = ""`.
- Produces: `Alert.muted: Mapped[bool]` (default False, server_default false), `Alert.pin_overround: Mapped[float | None]` (default None).
- Produces indexes: `ix_alert_created_at (created_at)`, `ix_alert_key (bookmaker_event_id, market_type, outcome)`, `ix_collector_run_bm_started (bookmaker_id, started_at)`, `ix_bookmaker_event_status_start (match_status, start_time)`.

- [ ] **Step 1: Failing tests**
  - `test_new_defaults`: `Settings(database_url="sqlite://")` has the six values above.
  - `test_web_base_url_trailing_slash_stripped`: `Settings(database_url="sqlite://", web_base_url="http://192.168.1.5:8080/").web_base_url == "http://192.168.1.5:8080"` (field validator).
  - `test_alert_muted_defaults_false` (tests/db/test_models.py): insert an `Alert` without `muted`/`pin_overround` → `muted is False`, `pin_overround is None`.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/test_config.py tests/db/test_models.py -v` → new tests FAIL.
- [ ] **Step 3:** Implement settings + model columns + `__table_args__` indexes.
- [ ] **Step 4:** Write migration `0002` (revision `"0002"`, down_revision `"0001"`): `add_column` for both alert columns (`muted` with `server_default=sa.false()`, not null), the four `create_index` calls; `downgrade` reverses. Verify against the live DB:
  `docker compose exec app alembic upgrade head` → succeeds; `docker compose exec db psql -U compbet -d compbet -c "\d alert"` shows `muted` and `pin_overround`. (Running app container picks it up on next restart anyway; entrypoint runs `alembic upgrade head`.)
- [ ] **Step 5:** Full suite `.venv/Scripts/python -m pytest -q` → all pass.
- [ ] **Step 6:** Commit `feat: settings and alert columns for high-odds rule and web`.

---

### Task 2: Detector – sharp move, relaxed margin, high-odds rule, muted alerts

**Files:**
- Modify: `src/compbet/detector.py`
- Test: `tests/test_detector.py`

**Interfaces:**
- Consumes: Task 1 settings and `Alert.muted`, `Alert.pin_overround`.
- Produces (used by Tasks 3 and 5):
  - `def sharp_move(session: Session, pin_be_id: int, market: MarketKey, outcome: Outcome, now: datetime, settings: Settings) -> PinnacleMove | None`
  - `def sk_unchanged_since(session: Session, sk_be_id: int, market: MarketKey, sk_outcome: Outcome, since: datetime) -> bool`
  - `def sk_outcome(outcome: Outcome, swapped: bool) -> Outcome` (public replacement for `_SWAP.get`).
  - `Edge` gains fields (append after `pinnacle_move`, all with defaults so existing constructors keep working): `sharp: PinnacleMove | None = None`, `pin_overround: float = 0.0`, `muted: bool = False`.
  - `record_new_alerts` persists `muted` and `pin_overround`.

**Rules (exact):**
- `sharp_move`: look at Pinnacle `odds_change` rows for (pin_be, market, line, outcome). Reference = highest non-NULL odds among rows with `observed_at >= now − move_window_minutes` **plus** the last row before that window (the value in force at window start). Latest = most recent row. Return `PinnacleMove(old=reference, new=latest.odds, at=<observed_at of the first row after the reference row>)` iff latest odds is not NULL and `latest ≤ reference × (1 − move_drop)`; else None.
- `sk_unchanged_since`: True iff no SK `odds_change` row for (sk_be, market, line, sk_outcome) has `observed_at > since`.
- Per Pinnacle market in `find_edges`: `ov = overround(pin_odds)`; skip market if `ov > max_overround_move`. Per outcome: `sharp = sharp_move(...)` and only kept if `sk_unchanged_since(..., sharp.at)`; if `ov > max_overround` and `sharp is None` → skip outcome. Edge threshold unchanged (`threshold_for(sport)`).
- High odds: if `sk_odds > high_odds_cutoff` then `muted = not (edge ≥ high_odds_edge − 1e-9 or sharp is not None)`; else `muted = False`.
- `record_new_alerts` dedupe: skip a new edge iff a last alert exists for the key **and** `edge < last.edge + realert_step − 1e-9` **and not** (`last.muted and not e.muted`). (Muted→loud always alerts.)
- Keep existing `pinnacle_move` (informational, last two rows) unchanged.

- [ ] **Step 1: Failing tests** (reuse helpers `setup`, `put`, `q`, `ev` in tests/test_detector.py; add Pinnacle rows at different times via `put(... at)`):
  - `test_sharp_move_detected`: Pinnacle away 12.41 at NOW−14 min, 9.94 at NOW−2 min → `sharp_move(...)` returns old `12.410`, new `9.940`, at NOW−2 min.
  - `test_sharp_move_below_drop_ignored`: 2.00 → 1.92 (4 %) → None.
  - `test_sharp_move_outside_window_ignored`: drop happened at NOW−20 min, nothing since → None.
  - `test_relaxed_overround_with_sharp_move`: reproduce De Treffers: Pinnacle 1X2 `1.149/8.86/12.41` at NOW−14 min then `1.13/7.53/9.94` at NOW−1 min (margin 11.8 %), Niké `1.10/8.80/18.00` last changed NOW−20 min → one edge for AWAY, `sharp` not None, `muted is False`, `pin_overround ≈ 0.118` (abs 1e-3).
  - `test_high_overround_without_move_skipped`: same final Pinnacle odds but no earlier row → no edges.
  - `test_sharp_ignored_when_sk_moved_after`: as relaxed test but Niké changed 18.00→17.50 at NOW−30 s (still edge) → no edge (margin 11.8 % and sharp discarded).
  - `test_overround_above_move_limit_skipped`: Pinnacle margin > 12 % with sharp move → no edges.
  - `test_high_odds_small_edge_muted`: Pinnacle `1.149/8.86/12.41` (6.4 %), Niké away 18.00 (edge ≈ 5.8 %) → edge `muted is True`.
  - `test_high_odds_big_edge_loud`: Niké away 19.50 vs fair ≈17.01 (edge ≥ 10 %) → `muted is False`.
  - `test_odds_at_cutoff_not_high`: SK odds exactly 10.00 with 4 % edge → `muted is False`.
  - `test_swapped_pair_uses_sk_outcome_for_move_check` (Review Focus 3): Niké lists teams reversed (swapped pairing), Niké changes its HOME (= canonical AWAY) after the Pinnacle move → sharp discarded.
  - `test_muted_then_loud_realerts_without_step`: record muted alert edge 0.058, then loud edge 0.049 → second alert created, `muted False`.
  - `test_muted_repeat_respects_step`: two muted edges 0.058 then 0.060 → only one alert.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/test_detector.py -v` → new tests FAIL.
- [ ] **Step 3:** Implement per Rules.
- [ ] **Step 4:** `.venv/Scripts/python -m pytest -q` → all pass (existing detector tests unchanged).
- [ ] **Step 5:** Commit `feat: sharp Pinnacle move, relaxed margin during moves, muted high-odds alerts`.

---

### Task 3: Telegram link and new message lines; runner skips muted

**Files:**
- Create: `src/compbet/fmt.py`
- Modify: `src/compbet/notify/telegram.py`, `src/compbet/runner.py`, `src/compbet/cli.py` (use `fmt.local_time`)
- Test: `tests/test_fmt.py`, `tests/notify/test_telegram.py`, `tests/test_runner.py`

**Interfaces:**
- Produces `compbet.fmt`: `LOCAL_TZ`, `num(value: Decimal | float, places: int) -> str` (half-up, comma), `pct(fraction: float, places: int = 1) -> str` (`0.0582 → "5,8 %"`), `line(value: Decimal) -> str`, `local_time(dt: datetime, fmt: str = "%d.%m. %H:%M") -> str`.
- Produces: `format_alert(edge: Edge, now: datetime, *, alert_id: int | None = None, web_base_url: str = "", max_overround: float = 0.07) -> str`.
- Consumes: Task 2 `Edge.sharp`, `Edge.pin_overround`, `Edge.muted`, `Alert.muted`.

**Message additions (exact Slovak copy, appended after existing lines, before the bookmaker URL line):**
- if `edge.sharp`: `📉 Pinnacle {old} → {new} pred {m} min, {bookmaker_name} nezmenené`
- if `edge.pin_overround > max_overround`: `⚠ marža Pinnacle {pct} – férový kurz menej presný`
- if `web_base_url and alert_id`: last line `{web_base_url}/a/{alert_id}`

- [ ] **Step 1: Failing tests**
  - `tests/test_fmt.py`: `num(D("2.445"), 2) == "2,45"`, `pct(0.0582) == "5,8 %"`, `local_time(datetime(2026,12,2,17,45,tzinfo=UTC)) == "02.12. 18:45"`.
  - `test_format_alert_sharp_line`: `make_edge(sharp=PinnacleMove(D("12.41"), D("9.94"), NOW - timedelta(minutes=8)))` → contains `"📉 Pinnacle 12,41 → 9,94 pred 8 min, Niké nezmenené"`.
  - `test_format_alert_overround_warning`: `pin_overround=0.118` → contains `"⚠ marža Pinnacle 11,8 % – férový kurz menej presný"`; with `0.06` → no `"⚠"`.
  - `test_format_alert_link_last`: `alert_id=11, web_base_url="http://192.168.1.5:8080"` → last line `"http://192.168.1.5:8080/a/11"`; with empty base → no `/a/` in text.
  - Existing telegram tests stay green unchanged.
  - `tests/test_runner.py::test_muted_alert_not_sent`: pipeline with a muted edge (high odds, small edge) and an enabled fake notifier → `send` not called, alert row `muted True, sent False`; a second pipeline run does not resend it.
- [ ] **Step 2:** Run those tests → FAIL.
- [ ] **Step 3:** Implement `fmt.py`; switch `telegram.py` and `cli.py` to it (delete their private duplicates). In `runner.pipeline_once`: `current` set built only from non-muted edges; `pending` query adds `Alert.muted.is_(False)`; call `format_alert(edge, now, alert_id=alert_id, web_base_url=settings.web_base_url, max_overround=settings.max_overround)`. `_edge_from_alert` sets `muted=alert.muted`, `pin_overround=alert.pin_overround or 0.0`.
- [ ] **Step 4:** `.venv/Scripts/python -m pytest -q` → all pass.
- [ ] **Step 5:** Commit `feat: telegram link to alert detail, sharp-move and margin lines; skip muted alerts`.

---

### Task 4: Web skeleton, Stav zberu page, Docker service

**Files:**
- Modify: `pyproject.toml` (deps `fastapi`, `uvicorn`, `jinja2`, `python-multipart`), `docker-compose.yml`, `README.md`, `.env.example`
- Create: `src/compbet/web/__init__.py`, `src/compbet/web/app.py`, `src/compbet/web/queries.py`, `src/compbet/web/templates/base.html`, `src/compbet/web/templates/status.html`, `src/compbet/web/templates/error.html`
- Test: `tests/web/__init__.py`, `tests/web/conftest.py`, `tests/web/test_status.py`

**Interfaces:**
- Produces: `create_app(session_factory: sessionmaker[Session], settings: Settings, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> FastAPI` and `create_app_from_env() -> FastAPI` (uvicorn `--factory` target; builds engine from `Settings()`).
- Produces `tests/web/conftest.py` fixtures: `client(session_factory)` → `TestClient(create_app(session_factory, Settings(database_url="sqlite://"), clock=lambda: NOW))` with `NOW = datetime(2026, 12, 1, 13, 20, tzinfo=UTC)` exported from the conftest module.
- Produces `queries.collector_status(session: Session, now: datetime, stale_minutes: int) -> list[CollectorStatus]` with dataclass `CollectorStatus(name: str, ok: bool, last_run_at: datetime | None, last_events: int, runs_24h: int, errors_24h: int, timeline: list[str], recent_errors: list[CollectorRun], recent_runs: list[CollectorRun])`. `ok` = last successful run with `events_count > 0` within `stale_minutes`. `timeline` = 96 buckets of 15 min covering the last 24 h, oldest first, each `"ok" | "error" | "none"` (`"error"` if any failed run in the bucket). `recent_errors` last 10 failed, `recent_runs` last 20 (any). One entry per bookmaker that has at least one run, ordered by name.
- Base template: nav `Upozornenia | Párovanie | Stav zberu | Štatistiky` (links `/alerts`, `/matching`, `/status`, `/stats`), `<meta name="viewport" content="width=device-width, initial-scale=1">`, inline CSS only, readable at 360 px width.
- Routes: `GET /` → 307 to `/alerts`; `GET /status`; `GET /healthz` → `{"ok": true}`. Error handler renders `error.html` for 404/400.

- [ ] **Step 1: Failing tests** (`tests/web/test_status.py`, seed `CollectorRun` rows directly):
  - `test_collector_status_ok_and_counts`: Pinnacle runs every 45 s for the last hour, one failed at NOW−30 min → `ok True`, `errors_24h == 1`, `len(timeline) == 96`, the bucket containing NOW−30 min is `"error"`.
  - `test_collector_status_stale`: last successful run NOW−20 min → `ok False`.
  - `test_status_page_renders`: GET `/status` → 200, contains `"Stav zberu"`, bookmaker name, the error text of the failed run.
  - `test_healthz`: → `{"ok": true}`.
  - `test_root_redirects`: GET `/` (follow_redirects=False) → 307, location `/alerts`.
- [ ] **Step 2:** Install deps with `python -m uv pip install --python .venv --no-binary markupsafe -e ".[dev]"` (antivirus blocks the markupsafe wheel), then `.venv/Scripts/python -m pytest tests/web -v` → FAIL.
- [ ] **Step 3:** Implement. Templates use `fmt` helpers registered as Jinja filters (`num`, `pct`, `local_time`). Every DB access uses `with session_factory() as s:` per request.
- [ ] **Step 4:** `docker-compose.yml`: add service
  ```yaml
  web:
    build: .
    env_file: .env
    environment:
      DATABASE_URL: postgresql+psycopg://compbet:compbet@db:5432/compbet
    entrypoint: ["uvicorn", "compbet.web.app:create_app_from_env", "--factory", "--host", "0.0.0.0", "--port", "8080"]
    ports:
      - "8080:8080"
    depends_on:
      app:
        condition: service_started
    restart: unless-stopped
  ```
  `.env.example`: add `WEB_BASE_URL=` with a comment. README (Slovak): section "Webový prehľad" – open `http://localhost:8080` on the PC; from a phone on the home Wi-Fi `http://<IP PC>:8080` (find IP via `ipconfig`, "IPv4 Address"); set `WEB_BASE_URL=http://<IP PC>:8080` for Telegram links; allow port 8080 in Windows Firewall if the phone can't connect; note that a changing DHCP IP breaks old links (reserve the IP in the router); no login – anyone on the Wi-Fi can see it and change pairings.
- [ ] **Step 5:** `.venv/Scripts/python -m pytest -q` → all pass. `docker compose up -d --build web app` then `curl -s http://127.0.0.1:8080/healthz` → `{"ok":true}`; `curl -s http://127.0.0.1:8080/status | grep -c "Pinnacle"` ≥ 1.
- [ ] **Step 6:** Commit `feat: web skeleton with collector status page and docker service`.

---

### Task 5: Alerts list, mobile alert detail, other markets, reject from detail

**Files:**
- Modify: `src/compbet/web/app.py`, `src/compbet/web/queries.py`
- Create: `src/compbet/web/chart.py`, templates `alerts.html`, `alert_detail.html`, `markets.html`
- Test: `tests/web/test_alerts.py`, `tests/web/test_chart.py`

**Interfaces:**
- Consumes: Task 2 `sharp_move`, `sk_unchanged_since`, `sk_outcome`; `storage.latest_quotes`; `fairodds.fair_odds/overround/edge`, `REQUIRED_OUTCOMES`; `matcher.reject_match`.
- Produces:
  - `queries.alert_list(session, *, sport: str | None, league: str | None, show_muted: bool, limit: int = 200) -> list[AlertRow]` (newest first; `AlertRow` has alert id, created_at, sport, league, home, away, market label, outcome label, sk_odds, fair_odds, edge, status `"odoslané" | "neodoslané" | "tiché"`).
  - `queries.market_view(session, sk_be: BookmakerEvent, pin_be: BookmakerEvent | None, market: MarketKey, settings, now) -> MarketView` with per-outcome rows `(label, sk_odds | None, pin_odds | None, fair | None, edge | None)`, `sk_margin | None`, `pin_margin | None`, `unreliable: bool` (`pin_margin > max_overround`). Missing/NULL quote → None, no fair/edge for that market if any Pinnacle outcome missing.
  - `queries.alert_detail(session, alert_id, now, settings) -> AlertDetail | None` with: event header (sport, league, start local, home, away), market/outcome labels, snapshot (alert sk/fair/edge, created_at), `pairing_rejected: bool` (`be.event_id != alert.event_id` or status not in `auto/manual`), `started: bool`, `live: MarketView | None` (None when rejected), live edge of the alert outcome, `sharp: PinnacleMove | None` with `sk_unchanged_minutes: int | None`, `history: ChartData` (SK and Pinnacle odds of the alert outcome over the last 2 h, step series), `sk_url`, `bookmaker_event_id`.
  - `chart.svg_lines(series: dict[str, list[tuple[datetime, Decimal]]], start: datetime, end: datetime, width: int = 300, height: int = 110) -> str` → `<svg>` with one `<polyline>` per non-empty series (step-shaped: value holds until next point and extends to `end`), labels, y-axis auto-scaled; empty input → `<svg>` with text "bez dát".
- Routes: `GET /alerts?sport=&league=&muted=1`; `GET /a/{alert_id}` (contains `<meta http-equiv="refresh" content="15">`); `GET /e/{bookmaker_event_id}/markets` (all markets Pinnacle and SK share for that pairing, via `market_view`); `POST /be/{bookmaker_event_id}/reject` with form field `next` (relative path only; otherwise `/matching`) → `reject_match`, 303 redirect to `next`.
- Detail page content and order per spec §6.1: header; main block (green when live edge ≥ threshold and not started and not rejected; text `Výhoda +5,8 %`, `upozornenie pred N min`; grey "Výhoda zanikla" when live edge below threshold); sharp-move block (`Pinnacle sa hýbe: 12,41 → 9,94 za N min. {bookmaker} nezmenené M min.`); reliability warning (`⚠ Marža Pinnacle 11,8 % – férový kurz je menej presný`) when `unreliable`; table 1/X/2 (or labels for the market) with rows bookmaker, Pinnacle, férový and margin column; chart; buttons `Otvoriť na Niké` (sk_url, `target=_blank`), `Ostatné trhy`; form button `Zlé párovanie – zrušiť` (plain POST form, no JS confirmation; placed apart from the other buttons so it is not hit by accident). Banners: `Párovanie zrušené – údaje z času upozornenia`, `Zápas už začal`.

- [ ] **Step 1: Failing tests** (seed via `persist_snapshot` + `ensure_canonical_events` + `match_unmatched` like tests/test_detector.py, then run `find_edges`/`record_new_alerts` to create real alerts):
  - `test_chart_step_series` (tests/web/test_chart.py): two series → output has 2 `<polyline`; empty dict → contains `bez dát`.
  - `test_detail_de_treffers`: De Treffers scenario from Task 2 → GET `/a/{id}` 200; body contains `18,00`, `Výhoda +`, `Pinnacle sa hýbe: 12,41 → 9,94`, `⚠ Marža Pinnacle 11,8 %`, `http-equiv="refresh"`, both margins `7,8 %` (Niké `1.10/8.80/18.00`) and `11,8 %`.
  - `test_detail_missing_quote`: after alert, Pinnacle AWAY becomes NULL (persist snapshot without that outcome) → 200, contains `kurz nedostupný`, no `Výhoda +`.
  - `test_detail_rejected_pairing`: POST `/be/{be_id}/reject` with `next=/a/{id}` → 303 to `/a/{id}`; GET → contains `Párovanie zrušené`, shows snapshot odds `18,00`, no Pinnacle live row.
  - `test_detail_swapped`: swapped pairing → SK row shows the SK odds of the swapped outcome in the correct column.
  - `test_detail_started`: clock after start → contains `Zápas už začal`, no `Výhoda +`.
  - `test_detail_unknown_404`: `/a/999` → 404 with error template; POST `/be/999/reject` → 404.
  - `test_reject_next_must_be_relative`: `next=https://evil.example` → redirect to `/matching`.
  - `test_alert_list_filters`: one loud + one muted alert → default list hides muted, `?muted=1` shows both with status `tiché`; `?sport=hockey` → none.
  - `test_markets_page`: `/e/{be_id}/markets` lists `1X2` and a total line both bookmakers have.
- [ ] **Step 2:** `.venv/Scripts/python -m pytest tests/web -v` → new tests FAIL.
- [ ] **Step 3:** Implement queries, chart, templates, routes.
- [ ] **Step 4:** `.venv/Scripts/python -m pytest -q` → all pass. `docker compose up -d --build web`; open `http://127.0.0.1:8080/a/<latest alert id>` (`docker compose exec db psql -U compbet -d compbet -tc "select max(id) from alert"`) → 200 via curl.
- [ ] **Step 5:** Commit `feat: alerts list, mobile alert detail with live odds and chart, other markets`.

---

### Task 6: Párovanie page (pending + auto-matched)

**Files:**
- Modify: `src/compbet/web/app.py`, `src/compbet/web/queries.py`
- Create: template `matching.html`
- Test: `tests/web/test_matching.py`

**Interfaces:**
- Consumes: `matcher.candidates(session, be_id, limit)`, `confirm_match(session, be_id, event_id, swapped)`, `reject_match`.
- Produces: `queries.pending_pairings(session, now, limit: int = 300) -> list[PairingRow]` (status `pending`, `start_time >= now`, ordered by start; each with bookmaker name, raw names/league/start and top-3 candidates `(event_id, "Home – Away", start, score, swapped)`); `queries.auto_pairings(session, now, limit: int = 300) -> list[PairingRow]` (status `auto`, start ≥ now, ordered by `match_confidence` ascending so the doubtful ones are first, with the paired event as the single candidate).
- Routes: `GET /matching?view=pending|auto` (default pending; tab counts in header); `POST /be/{be_id}/confirm` form `event_id`, `swapped` (`"1"`/absent), `next` → `confirm_match`, 303; `ValueError` → 400 error page. Reject reuses Task 5 route.

- [ ] **Step 1: Failing tests:**
  - `test_pending_lists_candidates`: one pending Niké event with a Pinnacle candidate → page shows raw names, candidate names, score, a confirm form with that `event_id`.
  - `test_confirm_sets_manual`: POST confirm → 303; bookmaker_event `match_status == "manual"`, `event_id` set; GET `/matching` no longer lists it.
  - `test_confirm_sport_mismatch_400`: confirm with a hockey event for a football pending → 400, status unchanged.
  - `test_auto_view_lists_low_confidence_first`: two auto pairings with confidence 0.91 and 1.0 → 0.91 appears first; reject button posts to `/be/{id}/reject`.
  - `test_past_events_hidden`: pending event started before NOW → not listed.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** `.venv/Scripts/python -m pytest -q` → all pass.
- [ ] **Step 5:** Commit `feat: web pairing page with confirm and reject`.

---

### Task 7: Štatistiky page and final wiring

**Files:**
- Modify: `src/compbet/web/app.py`, `src/compbet/web/queries.py`, `README.md`
- Create: template `stats.html`
- Test: `tests/web/test_stats.py`

**Interfaces:**
- Produces: `queries.alert_stats(session, now, days: int) -> list[StatRow]` grouped by `(sport, league)`: `alerts` (non-muted count), `muted` count, `avg_edge` (non-muted, None if 0), sorted by `alerts` desc. Route `GET /stats?days=7|30|0` (0 = all time, default 30). Page notes in Slovak that evaluation (výsledky, CLV) comes with milestone 2.

- [ ] **Step 1: Failing tests:** `test_alert_stats_groups`: 2 loud football alerts in league A (edges 0.04, 0.06) + 1 muted → row A `alerts 2, muted 1, avg_edge 0.05`; alert older than 30 days excluded with `days=30`, included with `days=0`. `test_stats_page_renders` → 200, contains `Štatistiky` and league name.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** full suite green.
- [ ] **Step 5:** Live check: `docker compose up -d --build app web`; `curl` each of `/alerts`, `/matching`, `/status`, `/stats` → 200. Find the PC's home-LAN IPv4 with `ipconfig` (Wi-Fi/Ethernet adapter, not vEthernet/WSL), set `WEB_BASE_URL=http://<ip>:8080` in `.env` (never commit `.env`), `docker compose up -d app`, and report the URL to the user so they can test it from the phone.
- [ ] **Step 6:** Commit `feat: web statistics page`.
