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


from compbet.matching.normalize import event_categories, league_categories  # noqa: E402


@pytest.mark.parametrize(
    "name,cats",
    [
        ("Valerenga ž.", {"women"}),
        ("CA Penarol Montevideo ž.", {"women"}),
        ("Sheffield W.", set()),  # dotted initial, not "women"
        ("Szabo B.", set()),  # dotted initial, not "reserve"
        ("Donald M.W.", set()),
        ("W-B/Scranton", set()),  # a leading letter is not a marker
        ("Manchester United W", {"women"}),
        ("Real Madrid B", {"reserve"}),
        ("Liberec jun.", {"youth"}),
    ],
)
def test_category_markers(name, cats):
    assert category_tokens(name) == frozenset(cats)


def test_women_marker_not_an_initial():
    assert normalize_name("Valerenga ž.") == "valerenga zeny"


@pytest.mark.parametrize(
    "league,cats",
    [
        ("Norway - Eliteserien Women", {"women"}),
        ("Nórsko ženy", {"women"}),
        ("ITF ženy Lima", {"women"}),
        ("UEFA - U19 Euro Championship Women Qualifiers", {"women", "youth"}),
        ("Kvalifikácia ME 19 ženy sk. A4", {"women", "youth"}),
        ("Czech Republic - Extraliga U20", {"youth"}),
        ("Česko Extraliga juniorov", {"youth"}),
        ("Russia - Junior Hockey League (MHL)", {"youth"}),
        ("MHL", {"youth"}),
        ("Portugalsko liga 23", {"youth"}),
        ("Argentina - Primera B Nacional", set()),
        ("England - League 1", set()),
        ("WTA 125k Quito - R1", set()),
        ("Taliansko Primavera pohár", {"youth"}),
    ],
)
def test_league_categories(league, cats):
    assert league_categories(league) == frozenset(cats)


def test_event_categories_merge_league_and_teams():
    assert event_categories("Valerenga ž.", "Lillehammer ž.", "Nórsko ženy", "football") == {"women"}
    assert event_categories("Valerenga", "Lillehammer IK", "Norway - Eliteserien Women", "football") == {"women"}
    assert event_categories("Čierna Hora ž.", "Moldavsko ž.", "Medzištátny ženy", "football") == {"women"}
    assert event_categories("Montenegro", "Moldova", "International - Friendlies", "football") == frozenset()
    # Niké ages are unreliable ("AC Milan 20 – Como 19" is U20 on Pinnacle): only youth yes/no
    assert event_categories("AC Milan 20", "Como 19", "Taliansko Primavera pohár", "football") == {"youth"}
    assert event_categories("AC Milan U20", "Como U20", "Italy - Primavera Cup", "football") == {"youth"}
    # reserve stays a per-team property
    assert event_categories("Dinamo Zagreb II", "X", "L", "football") == frozenset()
    # tennis: player names carry no category, only the league does
    assert event_categories("Szabo B.", "Mazzoni J.", "ITF ženy Heraklion", "tennis") == {"women"}
    assert event_categories("Milko M.", "Donald M.W.", "Challenger Trnava", "tennis") == frozenset()


@pytest.mark.parametrize(
    "nike,pinnacle",
    [
        ("Turecko", "Turkiye"),
        ("Turecko", "Turkey"),
        ("Česko", "Czechia"),
        ("Česko", "Czech Republic"),
        ("Bosna a Hercegovina", "Bosnia & Herzegovina"),
        ("Južná Kórea", "Korea Republic"),
        ("Kórea 17", "South Korea U17"),
        ("JAR", "South Africa"),
        ("Sev. Írsko 19", "Northern Ireland U19"),
        ("Luxembursko 19", "Luxembourg U19"),
        ("Pobrežie Slonoviny", "Côte d'Ivoire"),
        ("Spojené arabské emiráty", "UAE"),
        ("Taiwan", "Chinese Taipei"),
        ("Ekvádor", "Ecuador"),
    ],
)
def test_country_spellings_meet(nike, pinnacle):
    assert normalize_name(nike) == normalize_name(pinnacle)


from compbet.matching.normalize import fold  # noqa: E402


@pytest.mark.parametrize(
    "fortuna, pinnacle",
    [
        ("Mirassol SP", "Mirassol"),
        ("Fluminense RJ", "Fluminense"),
        ("Botafogo FR RJ", "Botafogo"),
        ("Coritiba PR", "Coritiba"),
        ("Bahia BA", "Bahia"),
        ("Internacional RS", "Internacional"),
        ("Cruzeiro EC MG", "Cruzeiro"),
        ("Ceara CE", "Ceara"),
        ("Kungalvs IK", "Kungalvs"),
        ("Kolding IF", "Kolding"),
        ("NK Karlovac", "Karlovac"),
        ("HŠK Zrinjski", "Zrinjski"),
        ("CD Tenerife", "Tenerife"),
    ],
)
def test_fortuna_suffixes_dropped(fortuna, pinnacle):
    assert normalize_name(fortuna) == normalize_name(pinnacle)


@pytest.mark.parametrize("name", ["Al Hilal", "Al Ahli", "Ma Long", "Se Ri Pak", "Pa Bridge"])
def test_state_codes_kept_when_not_last(name):
    assert normalize_name(name) == fold(name).lower()


def test_state_code_alone_kept():
    assert normalize_name("Sp") == "sp"

