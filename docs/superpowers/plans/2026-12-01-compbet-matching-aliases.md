# Matching: per-side aliases and pending re-score – Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Learned team aliases count per side of a match, and pending pairings are re-scored every matching round.

**Architecture:** Change only `src/compbet/matching/matcher.py`: `_score` resolves each side independently (known name/alias → 100, else existing `_name_score`), and `match_unmatched` processes `pending` rows together with `unmatched` ones. Thresholds and everything else unchanged.

**Tech Stack:** Python 3.12, SQLAlchemy 2, rapidfuzz, pytest.

**Spec:** [docs/superpowers/specs/2026-12-01-compbet-matching-aliases-design.md](../specs/2026-12-01-compbet-matching-aliases-design.md) (Slovak)

## Global Constraints

- Thresholds unchanged: `AUTO_MIN = 90.0`, `AUTO_MARGIN = 10.0`, `PENDING_MIN = 70.0`, `CATEGORY_CAP = 75.0`, start tolerance 15 min (tennis 6 h).
- Aliases are learned only by manual confirm (`_learn`), per (bookmaker, sport); never created automatically.
- `rejected`, `auto`, `manual` rows are never changed by `match_unmatched`.
- All existing tests in `tests/matching/test_matcher.py` and the rest of the suite stay green.

## Review Focus

1. A known side must not lift a category variant to auto: Niké "Čerepovec" known, other side "Magnitogorsk W" vs Pinnacle "Metallurg Magnitogorsk" → capped ≤ 75, pending at most. (Task 1)
2. Alias for team X must not match a Pinnacle event where X is the *other* side (home/away mix-up) for non-tennis. (Task 1)
3. A pending row whose re-score drops below 70 (e.g. candidate Pinnacle event moved > 15 min) goes back to `unmatched` with `event_id`, `match_confidence` None and `swapped` False. (Task 1)
4. Re-scoring a pending row whose best candidate changed updates `event_id` to the new best. (Task 1)
5. Past pending events (start ≤ now) are not touched. (Task 1)

---

### Task 1: Per-side alias scoring and pending re-score

**Files:**
- Modify: `src/compbet/matching/matcher.py` (`_score`, `match_unmatched`)
- Test: `tests/matching/test_matcher.py` (reuse helpers `ev`, `put`, `be`, `setup`; sport `Sport.HOCKEY` for the Čerepovec cases)

**Interfaces:**
- Produces: unchanged public signatures (`match_unmatched(session, bookmaker_code, now) -> MatchStats`, `candidates(...)`). `candidates()` benefits automatically because it uses `_ranked`/`_score`.

- [ ] **Step 1: Failing tests** (names and assertions; choose concrete names so each test FAILS on the current code – verify RED):
  - `test_one_known_side_auto`: Pinnacle "Severstal Cherepovets – Ak Bars Kazan" and Niké "Čerepovec – Ak Bars Kazan" → pending; `confirm_match`. Next week Pinnacle "Severstal Cherepovets – Metallurg Magnitogorsk", Niké "Čerepovec – Metallurg Magnitogorsk" → `match_status == "auto"`, `event_id` = that Pinnacle event.
  - `test_one_known_side_other_fuzzy_pending`: after the same confirm, Niké "Čerepovec – Metallurg Mg." vs Pinnacle "Severstal Cherepovets – Metallurg Magnitogorsk" → `"pending"` (score = text score of the unknown side, between 70 and 90 – assert `0.70 <= match_confidence < 0.90`).
  - `test_known_side_category_still_capped` (Review Focus 1): known Čerepovec, Niké opponent "Metallurg Magnitogorsk W" vs Pinnacle "Metallurg Magnitogorsk" → not `"auto"`, `match_confidence <= 0.75`.
  - `test_alias_on_wrong_side_not_used` (Review Focus 2): known Čerepovec (home); Pinnacle "Ak Bars Kazan – Severstal Cherepovets", Niké "Čerepovec – Ak Bars Kazan" (hockey) → not `"auto"`.
  - `test_pending_rescored_to_auto_after_confirm`: two Niké pending events with Čerepovec on the same day range (different opponents, both spelled identically to Pinnacle); confirm one; next `match_unmatched` → the other becomes `"auto"`; returned `MatchStats.auto == 1`.
  - `test_pending_dropped_to_unmatched` (Review Focus 3): a pending row; Pinnacle event start moved +2 h (`put` + `ensure_canonical_events`) → after `match_unmatched` status `"unmatched"`, `event_id is None`, `match_confidence is None`, `swapped is False`.
  - `test_pending_candidate_updated` (Review Focus 4): pending row pointing at event A; a better Pinnacle candidate B appears (exact names, same start) → row `"auto"` with `event_id == B`.
  - `test_past_pending_untouched` (Review Focus 5): pending row with start before NOW → status and `event_id` unchanged after `match_unmatched`.
  - `test_rejected_and_manual_untouched`: rows `rejected` and `manual` keep status and `event_id`.
- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest tests/matching/test_matcher.py -v` → new tests FAIL (record which and why).
- [ ] **Step 3:** Implement.
  - `_score(be, c, aliases)`: per side `s(raw, team_id, team_name) = 100.0 if _is_team(...) else _name_score(raw, team_name, sport)`; direct = min(home side, away side); tennis also computes swapped orientation the same way and keeps the better (swapped wins only if strictly greater) – return `(score, swapped)`. Category cap still applies through `_name_score` on the unknown side.
  - `match_unmatched`: select `match_status IN ("unmatched", "pending")` with `start_time > now`; for a row that falls below `PENDING_MIN`, set `match_status="unmatched"`, `event_id=None`, `match_confidence=None`, `swapped=False` (count in `stats.unmatched`). Keep the rest as is.
- [ ] **Step 4:** `.venv/Scripts/python -m pytest -q` → all pass (currently 261 + new).
- [ ] **Step 5:** Commit `feat: per-side alias matching and re-score of pending pairings`.
- [ ] **Step 6:** Live: `docker compose up -d --build app web` (never `down -v`; never touch `.env`). After ~2 min report counts: `docker compose exec -T db psql -U compbet -d compbet -tc "select match_status, count(*) from bookmaker_event be join bookmaker b on b.id=be.bookmaker_id where b.code<>'pinnacle' and start_time>now() group by 1"` (before and after the rebuild).
