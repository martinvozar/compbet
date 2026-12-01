from compbet.config import Settings
from compbet.domain import Sport


def test_threshold_override():
    s = Settings(database_url="sqlite://", edge_threshold_by_sport={"tennis": 0.05})
    assert s.threshold_for(Sport.TENNIS) == 0.05
    assert s.threshold_for(Sport.FOOTBALL) == 0.03
