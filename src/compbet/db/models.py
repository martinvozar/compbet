from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    false,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.types import TypeDecorator

PINNACLE = "pinnacle"
TIPSPORT_SK = "tipsport_sk"
NIKE_SK = "nike_sk"
FORTUNA_SK = "fortuna_sk"


class UTCDateTime(TypeDecorator):
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime not allowed; use timezone-aware values")
        return value.astimezone(UTC)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class Base(DeclarativeBase):
    pass


class Bookmaker(Base):
    __tablename__ = "bookmaker"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(100))


class Team(Base):
    __tablename__ = "team"
    __table_args__ = (UniqueConstraint("sport", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    sport: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(200))


class TeamAlias(Base):
    __tablename__ = "team_alias"
    __table_args__ = (UniqueConstraint("bookmaker_id", "sport", "alias"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    bookmaker_id: Mapped[int] = mapped_column(ForeignKey("bookmaker.id"))
    sport: Mapped[str] = mapped_column(String(30))
    alias: Mapped[str] = mapped_column(String(200))
    team_id: Mapped[int] = mapped_column(ForeignKey("team.id"))


class Event(Base):
    __tablename__ = "event"

    id: Mapped[int] = mapped_column(primary_key=True)
    sport: Mapped[str] = mapped_column(String(30))
    league: Mapped[str] = mapped_column(String(200))
    home_team_id: Mapped[int] = mapped_column(ForeignKey("team.id"))
    away_team_id: Mapped[int] = mapped_column(ForeignKey("team.id"))
    start_time: Mapped[datetime] = mapped_column(UTCDateTime())
    status: Mapped[str] = mapped_column(String(30), default="scheduled")
    home_score: Mapped[int | None] = mapped_column(Integer, default=None)
    away_score: Mapped[int | None] = mapped_column(Integer, default=None)
    result_detail: Mapped[str | None] = mapped_column(String(500), default=None)


class BookmakerEvent(Base):
    __tablename__ = "bookmaker_event"
    __table_args__ = (
        UniqueConstraint("bookmaker_id", "external_id"),
        Index("ix_bookmaker_event_status_start", "match_status", "start_time"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    bookmaker_id: Mapped[int] = mapped_column(ForeignKey("bookmaker.id"))
    external_id: Mapped[str] = mapped_column(String(100))
    sport: Mapped[str] = mapped_column(String(30))
    league_raw: Mapped[str] = mapped_column(String(200))
    home_raw: Mapped[str] = mapped_column(String(200))
    away_raw: Mapped[str] = mapped_column(String(200))
    start_time: Mapped[datetime] = mapped_column(UTCDateTime())
    url: Mapped[str] = mapped_column(String(500))
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime())
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime())
    event_id: Mapped[int | None] = mapped_column(ForeignKey("event.id"), default=None)
    # unmatched | pending | auto | manual | rejected
    match_status: Mapped[str] = mapped_column(String(20), default="unmatched")
    match_confidence: Mapped[float | None] = mapped_column(Float, default=None)
    swapped: Mapped[bool] = mapped_column(Boolean, default=False)


class OddsChange(Base):
    __tablename__ = "odds_change"
    __table_args__ = (
        Index(
            "ix_odds_change_lookup",
            "bookmaker_event_id", "market_type", "line", "outcome", "observed_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    bookmaker_event_id: Mapped[int] = mapped_column(ForeignKey("bookmaker_event.id"))
    market_type: Mapped[str] = mapped_column(String(30))
    line: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), default=None)
    outcome: Mapped[str] = mapped_column(String(30))
    odds: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), default=None)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime())


class CollectorRun(Base):
    __tablename__ = "collector_run"
    __table_args__ = (Index("ix_collector_run_bm_started", "bookmaker_id", "started_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    bookmaker_id: Mapped[int] = mapped_column(ForeignKey("bookmaker.id"))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    ok: Mapped[bool] = mapped_column(Boolean)
    events_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(2000), default=None)


class Alert(Base):
    __tablename__ = "alert"
    __table_args__ = (
        Index("ix_alert_created_at", "created_at"),
        Index("ix_alert_key", "bookmaker_event_id", "market_type", "outcome"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    bookmaker_event_id: Mapped[int] = mapped_column(ForeignKey("bookmaker_event.id"))
    event_id: Mapped[int] = mapped_column(ForeignKey("event.id"))
    market_type: Mapped[str] = mapped_column(String(30))
    line: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), default=None)
    outcome: Mapped[str] = mapped_column(String(30))
    sk_odds: Mapped[Decimal] = mapped_column(Numeric(8, 3))
    fair_odds: Mapped[Decimal] = mapped_column(Numeric(8, 3))
    edge: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    sent: Mapped[bool] = mapped_column(Boolean, default=False)
    muted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    pin_overround: Mapped[float | None] = mapped_column(Float, default=None)


class AlertEval(Base):
    __tablename__ = "alert_eval"
    __table_args__ = (Index("ix_alert_eval_result", "result", "status"),)

    alert_id: Mapped[int] = mapped_column(ForeignKey("alert.id"), primary_key=True)
    # closed | unpaired | no_data
    status: Mapped[str] = mapped_column(String(20))
    sk_outcome: Mapped[str | None] = mapped_column(String(30), default=None)
    pin_fair_close: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), default=None)
    sk_close: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), default=None)
    clv: Mapped[float | None] = mapped_column(Float, default=None)
    sk_move: Mapped[float | None] = mapped_column(Float, default=None)
    pin_move: Mapped[float | None] = mapped_column(Float, default=None)
    gap_close: Mapped[float | None] = mapped_column(Float, default=None)
    verdict: Mapped[str | None] = mapped_column(String(20), default=None)
    sk_first_move_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    closed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    result: Mapped[str | None] = mapped_column(String(10), default=None)
    profit: Mapped[float | None] = mapped_column(Float, default=None)
    result_tries: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    result_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)
    settled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), default=None)


def ensure_bookmaker(session: Session, code: str, name: str) -> Bookmaker:
    bm = session.scalar(select(Bookmaker).where(Bookmaker.code == code))
    if bm is None:
        bm = Bookmaker(code=code, name=name)
        session.add(bm)
        session.flush()
    return bm
