from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from compbet.db.models import Bookmaker, CollectorRun


def stale_collectors(
    session: Session, codes: list[str], now: datetime, stale_minutes: int
) -> list[str]:
    """Codes whose last successful non-empty run is older than stale_minutes.

    A collector that never succeeded is stale once its oldest run is that old;
    one with no runs at all is not (it simply has not started yet).
    """
    cutoff = now - timedelta(minutes=stale_minutes)
    stale: list[str] = []
    for code in codes:
        bm_id = session.scalar(select(Bookmaker.id).where(Bookmaker.code == code))
        if bm_id is None:
            continue
        last_ok = session.scalar(
            select(func.max(CollectorRun.finished_at)).where(
                CollectorRun.bookmaker_id == bm_id,
                CollectorRun.ok.is_(True),
                CollectorRun.events_count > 0,
            )
        )
        if last_ok is not None:
            if last_ok < cutoff:
                stale.append(code)
            continue
        first = session.scalar(
            select(func.min(CollectorRun.started_at)).where(CollectorRun.bookmaker_id == bm_id)
        )
        if first is not None and first < cutoff:
            stale.append(code)
    return stale


class HealthTracker:
    def __init__(self, names: dict[str, str]) -> None:
        self._names = names
        self._stale: set[str] = set()

    def forget(self, code: str) -> None:
        self._stale.discard(code)

    def transitions(self, stale: list[str], stale_minutes: int) -> list[str]:
        now_stale = set(stale)
        messages = [
            f"⚠️ {self._names.get(c, c)}: žiadne dáta {stale_minutes} min"
            for c in sorted(now_stale - self._stale)
        ]
        messages += [
            f"✅ {self._names.get(c, c)}: dáta opäť prichádzajú"
            for c in sorted(self._stale - now_stale)
        ]
        self._stale = now_stale
        return messages
