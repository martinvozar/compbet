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


import pytest

from compbet.matching.normalize import category_tokens


@pytest.mark.parametrize("name,cat", [("Lecce 20", "u20"), ("Cremonese 19", "u19"), ("Inter 23", "u23"), ("Roma 15", "u15")])
def test_trailing_youth_number(name, cat):
    assert category_tokens(name) == {cat}
    assert category_tokens(name) == category_tokens(name.rsplit(" ", 1)[0] + " U" + cat[1:])
    assert normalize_name(name) == normalize_name(name.rsplit(" ", 1)[0] + " U" + cat[1:])


@pytest.mark.parametrize(
    "name",
    ["Schalke 04", "1860 Munich", "Hannover 96", "95 Povazska Bystrica", "Bohemians 1905",
     "Mainz 05", "Lecce 24", "Lecce 14", "Lecce 20 Stars"],
)
def test_club_numbers_not_youth(name):
    assert category_tokens(name) == frozenset()


@pytest.mark.parametrize(
    "slovak,english",
    [
        ("Slovinsko", "slovenia"),
        ("Holandsko", "netherlands"),
        ("Čierna Hora", "montenegro"),
        ("Severné Macedónsko", "north macedonia"),
        ("USA", "usa"),
    ],
)
def test_country_translated(slovak, english):
    assert normalize_name(slovak) == english
    assert normalize_name(slovak) == normalize_name(english)


def test_country_keeps_category():
    assert normalize_name("Švédsko 19") == "sweden u19"


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Slovan Bratislava", "slovan bratislava"),
        ("Polonia Bytom", "polonia bytom"),
        ("Real Madrid", "real madrid"),
        ("Nemecko Hore", "nemecko hore"),
    ],
)
def test_club_with_country_word_unchanged(name, expected):
    assert normalize_name(name) == expected
