from compbet.config import Settings
from compbet.domain import Sport


def test_threshold_override():
    s = Settings(_env_file=None, database_url="sqlite://", edge_threshold_by_sport={"tennis": 0.05})
    assert s.threshold_for(Sport.TENNIS) == 0.05
    assert s.threshold_for(Sport.FOOTBALL) == 0.03


def test_margin_defaults_and_validation():
    import pytest

    s = Settings(_env_file=None, database_url="sqlite://")
    assert s.margin_method == "power" and s.max_overround == 0.07
    with pytest.raises(ValueError):
        Settings(_env_file=None, database_url="sqlite://", margin_method="bogus")


def test_new_defaults():
    s = Settings(_env_file=None, database_url="sqlite://")
    assert s.high_odds_cutoff == 10.0
    assert s.high_odds_edge == 0.10
    assert s.move_drop == 0.05
    assert s.move_window_minutes == 15
    assert s.max_overround_move == 0.12
    assert s.web_base_url == ""


def test_web_base_url_trailing_slash_stripped():
    s = Settings(_env_file=None, database_url="sqlite://", web_base_url="http://192.168.1.5:8080/")
    assert s.web_base_url == "http://192.168.1.5:8080"
