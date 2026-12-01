from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from compbet import fmt
from compbet.config import Settings
from compbet.db.session import make_engine, make_session_factory
from compbet.web import queries

TEMPLATES_DIR = Path(__file__).parent / "templates"


def create_app(
    session_factory: sessionmaker[Session],
    settings: Settings,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["num"] = fmt.num
    templates.env.filters["pct"] = fmt.pct
    templates.env.filters["local_time"] = fmt.local_time
    app.state.session_factory = session_factory
    app.state.settings = settings
    app.state.clock = clock
    app.state.templates = templates

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        message = "Stránka sa nenašla." if exc.status_code == 404 else str(exc.detail)
        return templates.TemplateResponse(
            request,
            "error.html",
            {"active": "", "status_code": exc.status_code, "message": message},
            status_code=exc.status_code,
        )

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/alerts", status_code=307)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/status")
    def status(request: Request):
        now = clock()
        with session_factory() as s:
            collectors = queries.collector_status(s, now, settings.stale_minutes)
        return templates.TemplateResponse(
            request,
            "status.html",
            {"active": "status", "collectors": collectors, "now": now, "refresh": 30},
        )

    return app


def create_app_from_env() -> FastAPI:
    settings = Settings()
    engine = make_engine(settings.database_url)
    return create_app(make_session_factory(engine), settings)
