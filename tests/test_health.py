from datetime import UTC, datetime, timedelta

from compbet.db.models import NIKE_SK, PINNACLE, CollectorRun, ensure_bookmaker
from compbet.health import HealthTracker, stale_collectors

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def add_run(session, code, at, ok=True, events=5):
    bm = ensure_bookmaker(session, code, code)
    session.add(CollectorRun(bookmaker_id=bm.id, started_at=at, finished_at=at, ok=ok,
                             events_count=events))
    session.commit()


def test_stale_detects_old_success(session):
    add_run(session, PINNACLE, NOW - timedelta(minutes=2))
    add_run(session, NIKE_SK, NOW - timedelta(minutes=20))
    assert stale_collectors(session, [PINNACLE, NIKE_SK], NOW, 15) == [NIKE_SK]


def test_stale_ignores_empty_and_failed_runs(session):
    add_run(session, NIKE_SK, NOW - timedelta(minutes=20))
    add_run(session, NIKE_SK, NOW - timedelta(minutes=1), events=0)
    add_run(session, NIKE_SK, NOW - timedelta(minutes=1), ok=False, events=0)
    assert stale_collectors(session, [NIKE_SK], NOW, 15) == [NIKE_SK]


def test_never_succeeded_stale_only_if_old_runs_exist(session):
    assert stale_collectors(session, [PINNACLE], NOW, 15) == []
    add_run(session, PINNACLE, NOW - timedelta(minutes=1), ok=False, events=0)
    assert stale_collectors(session, [PINNACLE], NOW, 15) == []
    add_run(session, NIKE_SK, NOW - timedelta(minutes=30), ok=False, events=0)
    assert stale_collectors(session, [NIKE_SK], NOW, 15) == [NIKE_SK]


def test_health_messages_only_on_change():
    t = HealthTracker({"pinnacle": "Pinnacle", "nike_sk": "Niké"}, stale_minutes=15)
    assert t.transitions([]) == []
    assert t.transitions(["nike_sk"]) == ["⚠️ Niké: žiadne dáta 15 min"]
    assert t.transitions(["nike_sk"]) == []
    assert t.transitions(["nike_sk", "pinnacle"]) == ["⚠️ Pinnacle: žiadne dáta 15 min"]
    assert t.transitions(["pinnacle"]) == ["✅ Niké: dáta opäť prichádzajú"]
    assert t.transitions([]) == ["✅ Pinnacle: dáta opäť prichádzajú"]
