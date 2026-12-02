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


def _s(**kw):
    return Settings(_env_file=None, database_url="sqlite://", **kw)


def test_defaults_unchanged():
    s = _s()
    assert s.edge_threshold == 0.03
    assert s.near_window_hours == 6
    assert s.far_window_hours == 48
    assert s.eval_close_delay_minutes == 5
    assert s.verdict_share == 0.6
    assert s.fortuna_totals_window_hours == 2
    assert s.fortuna_enabled is True and s.nike_enabled is True
    assert s.fortuna_request_delay_seconds == 0.25


def test_ranges_enforced():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        _s(near_interval_seconds=5)
    with pytest.raises(ValidationError):
        _s(fortuna_totals_window_hours=25)


def test_cross_field_validation():
    import pytest

    with pytest.raises(ValueError):
        _s(near_window_hours=48, far_window_hours=48)
    with pytest.raises(ValueError):
        _s(eval_fresh_after_minutes=10, eval_close_delay_minutes=5)


def test_admin_fields_excludes_secrets():
    from compbet.config import admin_fields

    fields = {f.name: f for f in admin_fields(_s())}
    assert {"edge_threshold", "fortuna_enabled", "eval_result_after_hours"} <= set(fields)
    for hidden in ("database_url", "telegram_bot_token", "telegram_chat_id",
                   "pinnacle_api_key", "web_base_url", "edge_threshold_by_sport"):
        assert hidden not in fields
    for f in fields.values():
        assert f.description
        assert f.group in ("zber", "detektor", "vyhodnotenie")
        assert f.type in ("bool", "int", "float", "str")
    assert fields["near_window_hours"].minimum == 1
    assert fields["near_window_hours"].maximum == 24
    assert fields["margin_method"].type == "str"
    assert fields["fortuna_enabled"].type == "bool"
    assert fields["fortuna_enabled"].minimum is None
    assert fields["edge_threshold"].value == 0.03


def test_provider_apply():
    import pytest

    from compbet.config import SettingsProvider

    p = SettingsProvider(_s())
    p.apply({"edge_threshold": 0.05})
    assert p.current().edge_threshold == 0.05
    with pytest.raises(ValueError):
        p.apply({"database_url": "x"})
    with pytest.raises(ValueError):
        p.apply({"bogus": 1})
    with pytest.raises(ValueError):
        p.apply({"edge_threshold": 5})
    assert p.current().edge_threshold == 0.05
