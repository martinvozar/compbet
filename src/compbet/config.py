from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from compbet.domain import Sport


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    pinnacle_api_key: str = ""  # optional; else fetched from pinnacle.com/config/app.json
    edge_threshold: float = 0.03
    edge_threshold_by_sport: dict[str, float] = {}
    realert_step: float = 0.02
    freshness_seconds: int = 90
    near_window_hours: int = 6
    far_window_hours: int = 48
    near_interval_seconds: int = 45
    far_interval_seconds: int = 420
    stale_minutes: int = 15
    margin_method: str = "power"  # "power" | "proportional"
    max_overround: float = 0.07  # skip Pinnacle markets with a larger margin

    @field_validator("margin_method")
    @classmethod
    def _check_margin_method(cls, v: str) -> str:
        if v not in ("power", "proportional"):
            raise ValueError("margin_method must be 'power' or 'proportional'")
        return v

    def threshold_for(self, sport: Sport) -> float:
        return self.edge_threshold_by_sport.get(sport.value, self.edge_threshold)
