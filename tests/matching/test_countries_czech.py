from compbet.matching.countries import COUNTRIES


def test_czech_maps_to_pinnacle_name():
    assert COUNTRIES["cesko"] == "czech republic"
    assert COUNTRIES["ceska republika"] == "czech republic"
