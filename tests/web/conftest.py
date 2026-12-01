from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from compbet.config import Settings
from compbet.web.app import create_app

NOW = datetime(2026, 12, 1, 13, 20, tzinfo=UTC)


@pytest.fixture
def client(session_factory):
    app = create_app(session_factory, Settings(database_url="sqlite://"), clock=lambda: NOW)
    return TestClient(app)
