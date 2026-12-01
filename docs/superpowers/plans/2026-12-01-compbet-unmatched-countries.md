# Unmatched tab and country dictionary – Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** National teams written in Slovak pair automatically with Pinnacle's English names, and unmatched SK events with a plausible Pinnacle candidate become visible and confirmable on the web.

**Architecture:** Task 1 adds a Slovak→English country map applied inside `normalize_name` when the whole team-name core is a country (category markers kept). Task 2 adds `unmatched_pairings` to `web/pairings.py`, a third tab on `/matching`, and makes `reject_match` keep aliases for rows that were never paired.

**Tech Stack:** Python 3.12, SQLAlchemy 2, rapidfuzz, FastAPI + Jinja2, pytest.

**Spec:** [docs/superpowers/specs/2026-12-01-compbet-unmatched-countries-design.md](../specs/2026-12-01-compbet-unmatched-countries-design.md) (Slovak)

## Global Constraints

- Thresholds unchanged: `AUTO_MIN = 90.0`, `AUTO_MARGIN = 10.0`, `PENDING_MIN = 70.0`, `CATEGORY_CAP = 75.0`, start tolerance 15 min (tennis 6 h).
- Country replacement only when the entire name core (tokens after folding, minus category words and stop tokens) equals a country; never word-by-word inside club names.
- Unmatched tab: status `unmatched`, start in `[now, now + 7 days]`, best candidate score `>= 40`, top 3 candidates, sorted by best score descending (ties: start time, id).
- Unmatched tab buttons: Potvrdiť / Potvrdiť (otočené) via existing `POST /be/{id}/confirm`; Zamietnuť via `POST /be/{id}/reject` with `mode=reject` (terminal). No auto-refresh.
- No DB migration. Web UI copy is Slovak.
- Never `docker compose down -v`; never read, print or commit `.env`; never POST to the live web server.

## Review Focus

1. Rejecting an unmatched row (never paired) must not delete learned aliases of its team names – today `reject_match` deletes aliases for `home_raw`/`away_raw` unconditionally (e.g. rejecting an ITF-style "Čerepovec – XYZ" would erase the confirmed Čerepovec alias). (Task 2)
2. Youth national team "Švédsko 19" vs Pinnacle "Sweden" must stay ≤ 75 (pending at most), never auto. (Task 1)
3. Club names containing a country word ("Slovan Bratislava", "Polonia Bytom", "Real Madrid", a hypothetical "Nemecko Hore") must normalize exactly as before. (Task 1)
4. The pending and auto views must not pay the cost of computing unmatched candidates (the tab label count for "Nespárované" is shown only while that view is open). (Task 2)
5. Past unmatched events and events more than 7 days out are not listed; Pinnacle's own rows never appear. (Task 2)

---

### Task 1: Slovak→English country dictionary in normalization

**Files:**
- Create: `src/compbet/matching/countries.py`
- Modify: `src/compbet/matching/normalize.py` (`normalize_name`)
- Test: `tests/matching/test_normalize.py`, `tests/matching/test_matcher.py` (reuse helpers there)

**Interfaces:**
- Produces: `COUNTRIES: dict[str, str]` – key = folded lowercase Slovak name (no diacritics, words space-separated, e.g. `"cierna hora"`), value = lowercase English name as Pinnacle writes it (e.g. `"montenegro"`). `normalize_name(name: str) -> str` signature unchanged.

- [ ] **Step 1: Build the map.** ~60 countries: all of Europe, plus the Americas, Asia, Africa and Oceania countries that appear in the data. Check Pinnacle's spelling with read-only queries, e.g. `docker compose exec -T db psql -U compbet -d compbet -tAc "select distinct home_raw from bookmaker_event be join bookmaker b on b.id=be.bookmaker_id where b.code='pinnacle' and league_raw ilike '%international%'"` (and the same for Niké `nike_sk`, `league_raw ~* 'medzištátny|kvalifikácia|majstrovstvá'`). Include the multi-word ones: Severné Macedónsko, Čierna Hora, Bosna a Hercegovina, Severné Írsko, Južná Kórea, Česko/Česká republika, Spojené arabské emiráty, Saudská Arábia, Pobrežie Slonoviny, Nový Zéland, Južná Afrika, plus USA → `usa`. Also add the countries in the live data that are missing from these lists.
- [ ] **Step 2: Failing tests** in `tests/matching/test_normalize.py`:
  - `test_country_translated`, parametrized: `normalize_name("Slovinsko") == "slovenia"`, `normalize_name("Holandsko") == normalize_name("Netherlands")`, `normalize_name("Čierna Hora") == "montenegro"`, `normalize_name("Severné Macedónsko") == normalize_name("North Macedonia")`.
  - `test_country_keeps_category`: `normalize_name("Švédsko 19") == "sweden u19"`.
  - `test_club_with_country_word_unchanged` (Review Focus 3), parametrized over `"Slovan Bratislava"`, `"Polonia Bytom"`, `"Real Madrid"` and `"Nemecko Hore"`: the result equals the value computed without the map. Assert the literal expected strings, e.g. `"nemecko hore"`.
  - In `tests/matching/test_matcher.py`:
    - `test_national_team_auto`: Pinnacle "Slovenia – Netherlands", Niké "Slovinsko – Holandsko", same start → `match_status == "auto"`.
    - `test_youth_national_team_not_auto` (Review Focus 2): Pinnacle "Sweden – Finland", Niké "Švédsko 19 – Fínsko 19" → status is not `"auto"` and `match_confidence <= 0.75`.
- [ ] **Step 3:** Run `.venv/Scripts/python -m pytest tests/matching -v`. The new tests must FAIL.
- [ ] **Step 4: Implement** in `normalize_name`. After `_youth_number`, split the tokens into core (non-category, non-stop) and the rest. If `" ".join(core)` is in `COUNTRIES`, replace the core with the English tokens and keep the category tokens in their original order after it. Otherwise keep the current behaviour unchanged.
- [ ] **Step 5:** Run `.venv/Scripts/python -m pytest -q`. Everything must pass.
- [ ] **Step 6:** Commit `feat: Slovak-English country names in team normalization`.

### Task 2: "Nespárované" tab

**Files:**
- Modify: `src/compbet/web/pairings.py`, `src/compbet/web/app.py` (`/matching` route), `src/compbet/web/templates/matching.html`, `src/compbet/matching/matcher.py` (`reject_match`)
- Test: `tests/web/test_matching.py` (helper `seed_pending(..., status="unmatched")`), `tests/matching/test_matcher.py`

**Interfaces:**
- Consumes: `candidates(session, be_id, limit)`, plus `PairingRow`, `PairingCandidate` and `TOP_CANDIDATES` from `pairings.py`.
- Produces: `unmatched_pairings(session: Session, now: datetime, limit: int = 300) -> list[PairingRow]` with module constants `UNMATCHED_DAYS = 7` and `UNMATCHED_MIN_SCORE = 40.0`.

- [ ] **Step 1: Failing tests**
  - `test_unmatched_tab_lists_candidates`: Niké "Slovan Bratislava – Spartak Trnava" with status `unmatched` and Pinnacle exact. `GET /matching?view=unmatched` shows the event name, the "Potvrdiť" button and `name="mode" value="reject"`.
  - `test_unmatched_low_score_hidden`: Niké "Abc Def – Ghi Jkl" (unmatched) vs Pinnacle "Slovan Bratislava – Spartak Trnava" → the Niké name is not on the page.
  - `test_unmatched_sorted_by_best_score`: two unmatched rows with different best scores (one ≥ 90 exact, one 40–89) → the higher-scoring one appears first in the HTML.
  - `test_unmatched_window` (Review Focus 5): a row starting `NOW - 1h` and one starting `NOW + 8 days` are both absent.
  - `test_unmatched_confirm_sets_manual`: posting confirm with `next=/matching?view=unmatched` → 303 to that URL and the row becomes `manual`.
  - `test_pending_view_skips_unmatched_work` (Review Focus 4): monkeypatch `pairings.unmatched_pairings` to raise; `GET /matching` and `GET /matching?view=auto` still return 200.
  - `test_reject_unpaired_row_keeps_aliases` (Review Focus 1, in `test_matcher.py`): confirm a Čerepovec pairing (alias learned). Take a second Niké row "Čerepovec – Xyz" with status `unmatched`, no event, and call `reject_match`. It becomes `rejected` and the Čerepovec alias still exists. The existing `test_confirm_then_reject_removes_aliases` must stay green.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/web/test_matching.py tests/matching -v`. The new tests must FAIL.
- [ ] **Step 3: Implement**
  - `reject_match`: delete aliases only when `be.event_id is not None` (the row was paired).
  - `unmatched_pairings`:
    - `_rows` gets an optional `until: datetime | None`.
    - Select `unmatched` rows ordered by start and id, up to `limit`.
    - Compute the top 3 candidates for each row.
    - Keep the rows whose best score is `>= UNMATCHED_MIN_SCORE`.
    - Sort by best score descending.
  - `/matching`:
    - Accept `view` in `pending|auto|unmatched`; any other value means `pending`.
    - Pass `n_unmatched = len(rows)` only when `view == "unmatched"`, otherwise `None`.
  - Template:
    - Third button "Nespárované" with ` ({{ n_unmatched }})` only when the count is not None.
    - Confirm buttons for `view in ('pending', 'unmatched')`.
    - Reject mode `reject` and label "Zamietnuť" for both of those views.
    - Empty text "Žiadne nespárované zápasy s kandidátom."
- [ ] **Step 4:** Run `.venv/Scripts/python -m pytest -q`. Everything must pass.
- [ ] **Step 5:** Commit `feat: unmatched pairings tab and keep aliases when rejecting unpaired rows`.
- [ ] **Step 6:** Live check moved to Task 3 Step 5 (one rebuild for the whole branch).

### Task 3: "Názvy" tab – how team names are paired

**Files:**
- Create: `src/compbet/web/names.py`, `src/compbet/web/templates/names.html`
- Modify: `src/compbet/web/app.py` (route `GET /names`), `src/compbet/web/templates/base.html` (nav link "Názvy" next to Párovanie), `src/compbet/web/templates/matching.html` (link to `/names`)
- Test: `tests/web/test_names.py`

**Interfaces:**
- Produces:
  - `NameRow(country: str, league: str, pin_name: str, sk_name: str, bookmaker: str, how: str)`, where `how` is one of `"rovnaký"`, `"alias"` or `"podobnosť"`.
  - `team_names(session: Session, sport: str, q: str | None = None) -> list[NameRow]`, sorted by country, league and pin_name. The country `"Medzinárodné / ostatné"` sorts last.
  - `country_of(league: str) -> str`.

- [ ] **Step 1: Failing tests**
  - `test_country_of`:
    - `country_of("Germany - Cup") == "Germany"`;
    - `country_of("Russia - Junior Hockey League (MHL)") == "Russia"`;
    - `country_of("NHL") == "Medzinárodné / ostatné"`;
    - `country_of("ITF Men Madrid - R1") == "Medzinárodné / ostatné"`. Only a prefix without digits and without the words ITF, ATP, WTA, Challenger or International counts as a country.
  - `test_names_from_paired_events`:
    - Data: a Niké row "Slovan Bratislava – Spartak Trnava" paired `auto` to the same Pinnacle names, and a `manual` row "Čerepovec – Ak Bars Kazan" confirmed to "Severstal Cherepovets – Ak Bars Kazan" (hockey, alias learned).
    - Football: both teams have `how == "rovnaký"`.
    - Hockey: "Čerepovec" ↔ "Severstal Cherepovets" has `how == "alias"`.
  - `test_names_swapped`: a `manual` row with `swapped=True` maps Niké home to the Pinnacle away team.
  - `test_names_dedup_and_excludes_unpaired`: two events with the same teams produce one row per team. `pending`, `unmatched` and `rejected` rows contribute nothing.
  - `test_names_search`: with `q="cherep"` (case-insensitive, matches either name) only the Čerepovec row is returned.
  - `test_names_page`: `GET /names?sport=hockey` returns 200 and shows "Severstal Cherepovets" and "Čerepovec". An invalid sport value falls back to football.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/web/test_names.py -v`. The new tests must FAIL.
- [ ] **Step 3: Implement.**
  - **Data:** take BookmakerEvent rows with `match_status in ("auto", "manual")` and a non-null `event_id`, excluding Pinnacle's own rows, joined to Event and Team. Ignore the time window, so past events count.
  - **Pairing names:** pair each side, `home_raw` with `away_raw`, against the Event's teams, honouring `swapped`. Deduplicate on (league, pin team id, sk raw name, bookmaker).
  - **How:**
    - `"rovnaký"` when raw == team name;
    - `"alias"` when a TeamAlias exists for (bookmaker, sport, raw) pointing to that team;
    - otherwise `"podobnosť"`.
  - **Page:**
    - sport filter (football, hockey, tennis) plus a text box `q`;
    - one `<h2>` per country, one `<h3>` per league;
    - a table with the columns Pinnacle, Niké and ako. Show `ako` as "rovnaký", "naučený" or "podobnosť".
    - No auto-refresh.
- [ ] **Step 4:** Run `.venv/Scripts/python -m pytest -q`. Everything must pass.
- [ ] **Step 5:** Commit `feat: names overview of paired team names by country and league`.
- [ ] **Step 6: Live check** of the whole branch.
  - Record the counts query before and after: `docker compose exec -T db psql -U compbet -d compbet -tc "select match_status, count(*) from bookmaker_event be join bookmaker b on b.id=be.bookmaker_id where b.code<>'pinnacle' and start_time>now() group by 1"`.
  - Rebuild with `docker compose up -d --build app web`.
  - After about 2 min, check with GET only: `curl -s -o NUL -w "%{http_code} %{time_total}" "http://localhost:8080/matching?view=unmatched"` and the same for `/names?sport=football`. Both must return 200; report the times and the number of listed rows.
  - Record the counts query before and after: `docker compose exec -T db psql -U compbet -d compbet -tc "select match_status, count(*) from bookmaker_event be join bookmaker b on b.id=be.bookmaker_id where b.code<>'pinnacle' and start_time>now() group by 1"`.
  - Rebuild with `docker compose up -d --build app web`.
  - After about 2 min, `curl -s "http://localhost:8080/matching?view=unmatched"` returns 200 (GET only). Report the number of listed rows and the page time (`curl -w "%{time_total}"`).
