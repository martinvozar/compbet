from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from compbet import fmt
from compbet.config import Settings, SettingsProvider, collector_enabled, load_settings
from compbet.db.models import Bookmaker
from compbet.db.session import make_engine, make_session_factory
from compbet.matching.matcher import confirm_match, reject_match
from compbet.web import chart, names, pairings, queries, stats

TEMPLATES_DIR = Path(__file__).parent / "templates"
SPORTS = (("football", "futbal"), ("hockey", "hokej"), ("tennis", "tenis"))
PERIODS = ((7, "7 dní"), (30, "30 dní"), (0, "Všetko"))
EDGE_FILTERS = ("5", "10", "20")  # minimum edge in % for the alert list
ALERTS_PAGE = 50  # archive page size
RECENT = timedelta(hours=24)  # alert list default window


def safe_next(target: str | None, default: str = "/matching") -> str:
    """Only same-site relative paths; anything else (open redirect) goes to `default`."""
    if not target or not target.startswith("/") or target.startswith("//"):
        return default
    if any(c in target for c in "\\\r\n"):
        return default
    return target


def create_app(
    session_factory: sessionmaker[Session],
    settings: Settings | SettingsProvider,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["num"] = fmt.num
    templates.env.filters["pct"] = fmt.pct
    templates.env.filters["local_time"] = fmt.local_time
    app.state.session_factory = session_factory
    provider = settings if isinstance(settings, SettingsProvider) else SettingsProvider(settings)
    app.state.settings_provider = provider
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

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return templates.TemplateResponse(
            request,
            "error.html",
            {"active": "", "status_code": 400, "message": "Neplatná požiadavka."},
            status_code=400,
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
        settings = provider.current()
        with session_factory() as s:
            disabled = frozenset(
                code
                for code in s.scalars(select(Bookmaker.code)).all()
                if not collector_enabled(settings, code)
            )
            collectors = queries.collector_status(s, now, settings.stale_minutes, disabled)
        return templates.TemplateResponse(
            request,
            "status.html",
            {"active": "status", "collectors": collectors, "now": now, "refresh": 30},
        )

    @app.get("/alerts")
    def alerts(
        request: Request,
        sport: str | None = None,
        league: str | None = None,
        muted: str | None = None,
        edge: str | None = None,
        bookmaker: str | None = None,
        view: str | None = None,
        page: int = 1,
    ):
        now = clock()
        settings = provider.current()
        show_muted = muted == "1"
        min_edge = edge if edge in EDGE_FILTERS else ""
        threshold = int(min_edge) / 100 if min_edge else None
        archive = view == "archive"
        page = max(page, 1)
        with session_factory() as s:
            bookmakers = queries.bookmaker_options(s)
        bookmaker = bookmaker if bookmaker in dict(bookmakers) else ""
        filters = {"sport": sport or None, "league": league or None,
                   "bookmaker": bookmaker or None}
        live = history = []
        pages = 1
        with session_factory() as s:
            if archive:
                total = queries.alert_count(s, **filters, show_muted=show_muted,
                                            min_edge=threshold)
                pages = max(1, -(-total // ALERTS_PAGE))
                page = min(page, pages)
                history = queries.alert_list(
                    s, **filters, show_muted=show_muted, min_edge=threshold,
                    limit=ALERTS_PAGE, offset=(page - 1) * ALERTS_PAGE, now=now,
                    settings=settings,
                )
            else:
                upcoming = queries.alert_list(
                    s, **filters, show_muted=True, upcoming_after=now, limit=500, now=now,
                    settings=settings,
                )
                live = queries.live_alerts(upcoming, threshold)
                live_ids = {r.id for r in live}
                history = [
                    r for r in queries.alert_list(
                        s, **filters, show_muted=show_muted, min_edge=threshold,
                        since=now - RECENT, limit=500, now=now, settings=settings,
                    )
                    if r.id not in live_ids
                ]
            leagues = queries.alert_leagues(s)
        return templates.TemplateResponse(
            request,
            "alerts.html",
            {
                "active": "alerts",
                "archive": archive,
                "live": live,
                "rows": history,
                "page": page,
                "pages": pages,
                "sports": SPORTS,
                "leagues": leagues,
                "sport": sport or "",
                "league": league or "",
                "show_muted": show_muted,
                "edge_filters": EDGE_FILTERS,
                "edge": min_edge,
                "bookmakers": bookmakers,
                "bookmaker": bookmaker,
                "refresh": 60,
            },
        )

    @app.get("/a/{alert_id}")
    def alert_detail(request: Request, alert_id: int):
        now = clock()
        settings = provider.current()
        with session_factory() as s:
            detail = queries.alert_detail(s, alert_id, now, settings)
        if detail is None:
            raise HTTPException(404)
        svg = chart.svg_lines(detail.history.series, detail.history.start, detail.history.end,
                            markers=detail.markers)
        return templates.TemplateResponse(
            request,
            "alert_detail.html",
            {"active": "alerts", "d": detail, "chart": Markup(svg), "now": now, "refresh": 15,
             "high_odds_cutoff": settings.high_odds_cutoff,
             "high_odds_edge": settings.high_odds_edge},
        )

    @app.get("/e/{be_id}/markets")
    def markets(request: Request, be_id: int):
        now = clock()
        settings = provider.current()
        with session_factory() as s:
            page = queries.markets_page(s, be_id, now, settings)
        if page is None:
            raise HTTPException(404)
        return templates.TemplateResponse(
            request,
            "markets.html",
            {"active": "alerts", "p": page, "now": now, "refresh": 15},
        )

    @app.get("/matching")
    def matching(request: Request, view: str = "pending"):
        now = clock()
        view = view if view in ("pending", "auto", "unmatched") else "pending"
        fetch = {
            "pending": pairings.pending_pairings,
            "auto": pairings.auto_pairings,
            "unmatched": pairings.unmatched_pairings,
        }[view]
        with session_factory() as s:
            n_pending, n_auto = pairings.counts(s, now)
            rows = fetch(s, now)
        n_unmatched = len(rows) if view == "unmatched" else None
        return templates.TemplateResponse(
            request,
            "matching.html",
            {"active": "matching", "view": view, "rows": rows, "n_pending": n_pending,
             "n_auto": n_auto, "n_unmatched": n_unmatched, "sport_names": dict(SPORTS)},
        )

    @app.get("/names")
    def names_page(request: Request, sport: str = "football", q: str = "", c: str = ""):
        sport = sport if sport in dict(SPORTS) else "football"
        q, c = q.strip(), c.strip()
        with session_factory() as s:
            view = names.names_view(s, sport, q or None, c or None)
        return templates.TemplateResponse(
            request,
            "names.html",
            {"active": "names", "view": view, "sports": SPORTS, "sport": sport, "q": q,
             "group": c},
        )

    @app.get("/stats")
    def stats_page(request: Request, days: int = 30, sport: str = "", muted: str = "",
                   bookmaker: str = ""):
        if days not in {p[0] for p in PERIODS}:
            raise HTTPException(400, "Neplatné obdobie.")
        sport = sport if sport in dict(SPORTS) else ""
        show_muted = muted == "1"
        with session_factory() as s:
            bookmakers = queries.bookmaker_options(s)
            bookmaker = bookmaker if bookmaker in dict(bookmakers) else ""
            page = stats.evaluation(s, clock(), days, sport or None, show_muted,
                                    bookmaker or None)
        return templates.TemplateResponse(
            request,
            "stats.html",
            {"active": "stats", "page": page, "days": days, "periods": PERIODS,
             "sports": SPORTS, "sport": sport, "show_muted": show_muted,
             "bookmakers": bookmakers, "bookmaker": bookmaker},
        )

    @app.post("/be/{be_id}/confirm")
    def confirm(
        be_id: int,
        event_id: int = Form(...),
        swapped: str | None = Form(None),
        next: str | None = Form(None),  # noqa: A002 - form field name
    ):
        with session_factory() as s:
            try:
                confirm_match(s, be_id, event_id, swapped == "1")
            except ValueError as exc:
                if "sport mismatch" in str(exc):
                    raise HTTPException(400, "Iný šport – párovanie nie je možné.") from None
                raise HTTPException(400, "Zápas alebo udalosť neexistuje.") from None
            except IntegrityError:
                s.rollback()
                raise HTTPException(
                    409, "Párovanie sa práve zmenilo. Skúste to znova."
                ) from None
        return RedirectResponse(safe_next(next), status_code=303)

    @app.post("/be/{be_id}/reject")
    def reject(
        be_id: int,
        next: str | None = Form(None),  # noqa: A002 - form field name
        mode: str | None = Form(None),
    ):
        with session_factory() as s:
            try:
                reject_match(s, be_id, back_to_pending=mode == "unpair")
            except ValueError:
                raise HTTPException(404) from None
        return RedirectResponse(safe_next(next), status_code=303)

    return app


def create_app_from_env() -> FastAPI:
    provider = SettingsProvider(load_settings())
    engine = make_engine(provider.current().database_url)
    return create_app(make_session_factory(engine), provider)
