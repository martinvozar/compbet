import logging
from dataclasses import dataclass
from typing import Any

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from compbet.domain import Sport

log = logging.getLogger(__name__)


def _f(default: Any, description: str, group: str, unit: str = "", **bounds: Any) -> Any:
    """Admin-editable setting: Slovak description, range (ge/le) and form metadata."""
    return Field(
        default,
        description=description,
        json_schema_extra={"group": group, "unit": unit, "admin": True},
        **bounds,
    )


def _hidden(default: Any = ...) -> Any:
    """Setting that is never exposed through the admin form."""
    return Field(default, json_schema_extra={"admin": False})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = _hidden()
    telegram_bot_token: str = _hidden("")
    telegram_chat_id: str = _hidden("")
    pinnacle_api_key: str = _hidden("")  # optional; else fetched from pinnacle.com/config/app.json

    # --- detektor ---
    edge_threshold: float = _f(
        0.03,
        "Minimálna výhoda (edge) kurzu proti férovému kurzu Pinnacle na upozornenie.",
        "detektor",
        ge=0.005,
        le=0.5,
    )
    edge_threshold_by_sport: dict[str, float] = _hidden({})
    realert_step: float = _f(
        0.02,
        "O koľko musí výhoda vyrásť, aby sa upozornenie na ten istý tip poslalo znova.",
        "detektor",
        ge=0,
        le=0.5,
    )
    freshness_seconds: int = _f(
        90,
        "Najstarší povolený údaj o kurze (v sekundách), ktorý ešte považujeme za čerstvý.",
        "detektor",
        "s",
        ge=30,
        le=900,
    )
    margin_method: str = _f(
        "power",  # "power" | "proportional"
        "Metóda odstránenia marže Pinnacle: power alebo proportional.",
        "detektor",
    )
    max_overround: float = _f(  # skip Pinnacle markets with a larger margin
        0.07, "Trhy Pinnacle s väčšou maržou sa preskočia.", "detektor", ge=0.01, le=0.5
    )
    high_odds_cutoff: float = _f(
        10.0, "Od tohto kurzu sa vyžaduje vyššia minimálna výhoda.", "detektor", ge=2, le=100
    )
    high_odds_edge: float = _f(
        0.10,
        "Minimálna výhoda pre vysoké kurzy (nad hranicou vysokého kurzu).",
        "detektor",
        ge=0,
        le=1,
    )
    move_drop: float = _f(
        0.05,
        "Pokles férového kurzu Pinnacle v okne, od ktorého sa tip považuje za pohyb trhu.",
        "detektor",
        ge=0,
        le=1,
    )
    move_window_minutes: int = _f(
        15,
        "Dĺžka okna na sledovanie pohybu kurzu Pinnacle.",
        "detektor",
        "min",
        ge=1,
        le=240,
    )
    max_overround_move: float = _f(
        0.12,
        "Najväčšia marža Pinnacle, pri ktorej sa ešte posudzuje pohyb trhu.",
        "detektor",
        ge=0.01,
        le=0.5,
    )

    # --- zber ---
    near_window_hours: int = _f(
        6,
        "Zápasy so začiatkom do tohto počtu hodín sa sťahujú v blízkej (častej) slučke.",
        "zber",
        "h",
        ge=1,
        le=24,
    )
    far_window_hours: int = _f(
        48,
        "Zápasy so začiatkom do tohto počtu hodín sa sťahujú v ďalekej (zriedkavej) slučke.",
        "zber",
        "h",
        ge=6,
        le=168,
    )
    near_interval_seconds: int = _f(
        45, "Pauza medzi cyklami blízkej slučky.", "zber", "s", ge=15, le=600
    )
    far_interval_seconds: int = _f(
        420, "Pauza medzi cyklami ďalekej slučky.", "zber", "s", ge=60, le=3600
    )
    stale_minutes: int = _f(
        15,
        "Po koľkých minútach bez nových údajov sa zberač považuje za nefunkčný.",
        "zber",
        "min",
        ge=5,
        le=240,
    )
    nike_enabled: bool = _f(True, "Zapnúť zber kurzov z Niké.", "zber")
    fortuna_enabled: bool = _f(True, "Zapnúť zber kurzov z Fortuny.", "zber")
    fortuna_totals_window_hours: int = _f(
        2,
        "Futbalové zápasy Fortuny so začiatkom do tohto počtu hodín majú aj trh počtu gólov "
        "(0 = vypnuté). Pozor: skrátenie za behu zapíše NULL riadky (\"tip zmizol\") pre "
        "vypadnuté línie.",
        "zber",
        "h",
        ge=0,
        le=24,
    )
    fortuna_request_delay_seconds: float = _f(
        0.25, "Pauza medzi dopytmi na Fortunu.", "zber", "s", ge=0, le=5
    )

    # --- vyhodnotenie ---
    eval_close_delay_minutes: int = _f(
        5,
        "Koľko minút pred začiatkom zápasu sa berie uzatvárací kurz.",
        "vyhodnotenie",
        "min",
        ge=1,
        le=60,
    )
    eval_close_at_minutes: int = _f(
        1,
        "Koľko minút pred začiatkom sa uzatvárací kurz najneskôr hľadá.",
        "vyhodnotenie",
        "min",
        ge=0,
        le=15,
    )
    eval_null_fallback_minutes: int = _f(
        60,
        "Náhradný čas uzatvorenia (v minútach), keď zápas nemá známy začiatok.",
        "vyhodnotenie",
        "min",
        ge=5,
        le=240,
    )
    eval_fresh_before_minutes: int = _f(
        15,
        "Ako dávno pred uzatvorením môže byť posledný kurz, aby bol ešte čerstvý.",
        "vyhodnotenie",
        "min",
        ge=1,
        le=120,
    )
    eval_fresh_after_minutes: int = _f(
        5,
        "Ako dlho po uzatvorení môže byť kurz, aby bol ešte čerstvý.",
        "vyhodnotenie",
        "min",
        ge=0,
        le=60,
    )
    eval_bounce_minutes: int = _f(
        2,
        "Krátky návrat kurzu kratší ako tento čas sa pri pohybe ignoruje.",
        "vyhodnotenie",
        "min",
        ge=0,
        le=30,
    )
    eval_ignore_last_minutes: int = _f(
        5,
        "Posledných pár minút pred začiatkom sa pri hodnotení pohybu ignoruje.",
        "vyhodnotenie",
        "min",
        ge=0,
        le=60,
    )
    eval_result_after_hours: int = _f(
        3,
        "Po koľkých hodinách od začiatku zápasu sa prvýkrát hľadá výsledok.",
        "vyhodnotenie",
        "h",
        ge=1,
        le=24,
    )
    eval_result_retry_minutes: int = _f(
        30,
        "Po koľkých minútach sa znova skúša nenájdený výsledok.",
        "vyhodnotenie",
        "min",
        ge=5,
        le=360,
    )
    eval_result_give_up_days: int = _f(
        3, "Po koľkých dňoch sa hľadanie výsledku vzdá.", "vyhodnotenie", ge=1, le=14
    )
    eval_results_per_run: int = _f(
        20, "Najviac koľko výsledkov sa spracuje v jednom behu.", "vyhodnotenie", ge=1, le=200
    )
    eval_interval_seconds: int = _f(
        300, "Pauza medzi behmi vyhodnocovania.", "vyhodnotenie", "s", ge=60, le=3600
    )
    verdict_none_below: float = _f(
        0.25,
        "Pod touto hranicou pohybu sa verdikt neudelí (nikto nedobehol).",
        "vyhodnotenie",
        ge=0,
        le=1,
    )
    verdict_share: float = _f(
        0.6,
        "Podiel pohybu, ktorý stávkovka musí dobehnúť, aby dobehla Pinnacle.",
        "vyhodnotenie",
        ge=0.5,
        le=1,
    )
    verdict_diverged_above: float = _f(
        1.25,
        "Nad touto hranicou pomeru sa kurz považuje za rozbehnutý opačným smerom.",
        "vyhodnotenie",
        ge=1,
        le=5,
    )

    web_base_url: str = _hidden("")

    @field_validator("web_base_url")
    @classmethod
    def _strip_web_base_url(cls, v: str) -> str:
        return v.rstrip("/")

    @field_validator("margin_method")
    @classmethod
    def _check_margin_method(cls, v: str) -> str:
        if v not in ("power", "proportional"):
            raise ValueError("margin_method must be 'power' or 'proportional'")
        return v

    @model_validator(mode="after")
    def _check_relations(self) -> "Settings":
        if self.near_window_hours >= self.far_window_hours:
            raise ValueError("near_window_hours must be less than far_window_hours")
        if self.eval_fresh_after_minutes > self.eval_close_delay_minutes:
            raise ValueError("eval_fresh_after_minutes must not exceed eval_close_delay_minutes")
        return self

    def threshold_for(self, sport: Sport) -> float:
        return self.edge_threshold_by_sport.get(sport.value, self.edge_threshold)


@dataclass(frozen=True)
class AdminField:
    name: str
    group: str
    unit: str
    description: str
    type: str  # "bool" | "int" | "float" | "str"
    minimum: float | None
    maximum: float | None
    default: object
    value: object


def _is_admin(name: str) -> bool:
    info = Settings.model_fields.get(name)
    extra = info.json_schema_extra if info is not None else None
    return isinstance(extra, dict) and bool(extra.get("admin"))


def _bound(metadata: list[Any], attr: str) -> float | None:
    for m in metadata:
        if hasattr(m, attr):
            return getattr(m, attr)
    return None


def admin_fields(settings: Settings) -> list[AdminField]:
    out: list[AdminField] = []
    for name, info in Settings.model_fields.items():
        if not _is_admin(name):
            continue
        extra: dict[str, Any] = info.json_schema_extra  # type: ignore[assignment]
        typ = {bool: "bool", int: "int", float: "float"}.get(info.annotation, "str")  # type: ignore[arg-type]
        out.append(
            AdminField(
                name=name,
                group=str(extra["group"]),
                unit=str(extra.get("unit", "")),
                description=info.description or "",
                type=typ,
                minimum=_bound(info.metadata, "ge"),
                maximum=_bound(info.metadata, "le"),
                default=info.default,
                value=getattr(settings, name),
            )
        )
    return out


class SettingsProvider:
    """Holds the current Settings; loops call current() at the start of every cycle."""

    def __init__(self, base: Settings) -> None:
        self._current = base

    def current(self) -> Settings:
        return self._current

    def apply(self, overrides: dict[str, object]) -> None:
        for key in overrides:
            if key not in Settings.model_fields:
                raise ValueError(f"unknown setting: {key}")
            if not _is_admin(key):
                raise ValueError(f"setting is not editable: {key}")
        # pydantic's ValidationError is a ValueError, so failures surface as ValueError
        self._current = Settings.model_validate({**self._current.model_dump(), **overrides})


_RELATION_FIELDS = (
    "near_window_hours",
    "far_window_hours",
    "eval_fresh_after_minutes",
    "eval_close_delay_minutes",
)

_COLLECTOR_FLAGS = {"nike_sk": "nike_enabled", "fortuna_sk": "fortuna_enabled"}


def collector_enabled(settings: Settings, code: str) -> bool:
    """Whether the collector with this bookmaker code is switched on (unknown codes: True)."""
    flag = _COLLECTOR_FLAGS.get(code)
    return True if flag is None else bool(getattr(settings, flag))


def load_settings(**kwargs: Any) -> Settings:
    """Build Settings; an invalid admin value (e.g. from env) falls back to its default.

    Non-admin failures (database_url, ...) are re-raised: the app cannot run without them.
    """
    try:
        return Settings(**kwargs)
    except ValidationError as exc:
        errors = exc.errors()
        drop: dict[str, Any] = {}
        for err in errors:
            loc = err["loc"]
            if not loc:  # cross-field validator
                for name in _RELATION_FIELDS:
                    drop[name] = Settings.model_fields[name].default
                log.error("invalid settings combination (%s); using defaults for %s",
                          err["msg"], ", ".join(_RELATION_FIELDS))
            elif isinstance(loc[0], str) and _is_admin(loc[0]):
                drop[loc[0]] = Settings.model_fields[loc[0]].default
                log.error(
                    "invalid setting %s=%r (%s); using default %r",
                    loc[0], err.get("input"), err["msg"], drop[loc[0]],
                )
            else:
                raise
        return Settings(**{**kwargs, **drop})
