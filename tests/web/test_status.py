from datetime import timedelta

from compbet.db.models import Bookmaker, CollectorRun
from compbet.web.queries import collector_status
from tests.web.conftest import NOW


def _seed(session_factory, *, last_ok_age=None, with_error=True):
    with session_factory() as s:
        bm = Bookmaker(code="pinnacle", name="Pinnacle")
        s.add(bm)
        s.flush()
        if last_ok_age is not None:
            s.add(CollectorRun(bookmaker_id=bm.id, started_at=NOW - last_ok_age,
                               finished_at=NOW - last_ok_age, ok=True, events_count=10))
        else:
            for i in range(80):
                t = NOW - timedelta(seconds=45 * i)
                s.add(CollectorRun(bookmaker_id=bm.id, started_at=t, finished_at=t,
                                   ok=True, events_count=10))
        if with_error:
            t = NOW - timedelta(minutes=30)
            s.add(CollectorRun(bookmaker_id=bm.id, started_at=t, finished_at=t,
                               ok=False, events_count=0, error="boom timeout"))
        s.commit()


def test_collector_status_ok_and_counts(session_factory):
    _seed(session_factory)
    with session_factory() as s:
        (st,) = collector_status(s, NOW, 15)
    assert st.name == "Pinnacle"
    assert st.ok is True
    assert st.errors_24h == 1
    assert st.runs_24h == 81
    assert len(st.timeline) == 96
    idx = int((NOW - timedelta(minutes=30) - (NOW - timedelta(hours=24))) / timedelta(minutes=15))
    assert st.timeline[idx] == "error"
    assert st.timeline[-1] == "ok"
    assert st.timeline[0] == "none"
    assert len(st.recent_errors) == 1
    assert len(st.recent_runs) == 20


def test_collector_status_stale(session_factory):
    _seed(session_factory, last_ok_age=timedelta(minutes=20), with_error=False)
    with session_factory() as s:
        (st,) = collector_status(s, NOW, 15)
    assert st.ok is False


def test_status_page_renders(client, session_factory):
    _seed(session_factory)
    r = client.get("/status")
    assert r.status_code == 200
    assert "Stav zberu" in r.text
    assert "Pinnacle" in r.text
    assert "boom timeout" in r.text


def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True}


def test_root_redirects(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/alerts"


def test_web_uses_provider(session_factory):
    from fastapi.testclient import TestClient

    from compbet.config import Settings, SettingsProvider
    from compbet.web.app import create_app

    _seed(session_factory, last_ok_age=timedelta(minutes=20), with_error=False)
    provider = SettingsProvider(Settings(_env_file=None, database_url="sqlite://"))
    app = create_app(session_factory, provider, clock=lambda: NOW)
    assert app.state.settings_provider is provider
    c = TestClient(app)
    assert "nefunguje" in c.get("/status").text
    provider.apply({"stale_minutes": 60})
    assert "v poriadku" in c.get("/status").text


def test_create_app_wraps_plain_settings(session_factory):
    from compbet.config import Settings
    from compbet.web.app import create_app

    s = Settings(_env_file=None, database_url="sqlite://")
    assert create_app(session_factory, s).state.settings_provider.current() is s


def test_collector_status_marks_disabled(session_factory):
    _seed(session_factory)
    with session_factory() as s:
        (st,) = collector_status(s, NOW, 15, frozenset({"pinnacle"}))
    assert st.enabled is False
    with session_factory() as s:
        (st,) = collector_status(s, NOW, 15)
    assert st.enabled is True
