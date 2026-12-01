from compbet.matching.normalize import normalize_name


def test_normalize():
    assert normalize_name("ŠK Slovan Bratislava") == normalize_name("Slovan Bratislava")
    assert normalize_name("Slovan Bratislava") == "slovan bratislava"


def test_diacritics_and_punctuation():
    assert normalize_name("FK Dukla Banská Bystrica") == "dukla banska bystrica"
    assert normalize_name("Newcastle Utd.") == normalize_name("Newcastle United")
    assert normalize_name("HC Košice") == "kosice"


def test_tennis_initials_dropped():
    assert normalize_name("Djokovič N.") == "djokovic"
    assert normalize_name("Shah K.S.") == "shah"
    assert normalize_name("Novak Djokovic") == "novak djokovic"


def test_stop_tokens_only_name_not_empty():
    assert normalize_name("FC") == "fc"
