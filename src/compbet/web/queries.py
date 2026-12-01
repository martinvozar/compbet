from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from compbet.db.models import Bookmaker, CollectorRun

BUCKET = timedelta(minutes=15)
BUCKETS = 96


@dataclass
class CollectorStatus:
    name: str
    ok: bool
    last_run_at: datetime | None
    last_events: int
    runs_24h: int
    errors_24h: int
    timeline: list[str]
    recent_errors: list[CollectorRun]
    recent_runs: list[CollectorRun]


def collector_status(session: Session, now: datetime, stale_minutes: int) -> list[CollectorStatus]:
    since = now - BUCKET * BUCKETS
    result = []
    bookmakers = session.scalars(select(Bookmaker).order_by(Bookmaker.name)).all()
    for bm in bookmakers:
        base = select(CollectorRun).where(CollectorRun.bookmaker_id == bm.id)
        recent_runs = list(
            session.scalars(base.order_by(CollectorRun.started_at.desc()).limit(20))
        )
        if not recent_runs:
            continue
        recent_errors = list(
            session.scalars(
                base.where(CollectorRun.ok.is_(False))
                .order_by(CollectorRun.started_at.desc())
                .limit(10)
            )
        )
        last_good = session.scalars(
            base.where(CollectorRun.ok.is_(True), CollectorRun.events_count > 0)
            .order_by(CollectorRun.started_at.desc())
            .limit(1)
        ).first()
        window = list(session.scalars(base.where(CollectorRun.started_at >= since)))
        timeline = ["none"] * BUCKETS
        for run in window:
            idx = int((run.started_at - since) / BUCKET)
            if not 0 <= idx < BUCKETS:
                continue
            if not run.ok:
                timeline[idx] = "error"
            elif timeline[idx] == "none":
                timeline[idx] = "ok"
        ok = last_good is not None and now - last_good.started_at <= timedelta(
            minutes=stale_minutes
        )
        result.append(
            CollectorStatus(
                name=bm.name,
                ok=ok,
                last_run_at=recent_runs[0].started_at,
                last_events=recent_runs[0].events_count,
                runs_24h=len(window),
                errors_24h=sum(1 for r in window if not r.ok),
                timeline=timeline,
                recent_errors=recent_errors,
                recent_runs=recent_runs,
            )
        )
    return result
