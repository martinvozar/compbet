import re
import unicodedata
from functools import lru_cache

from compbet.matching.countries import COUNTRIES, ENGLISH_VARIANTS

STOP_TOKENS = frozenset(
    "fc fk sk hc hk mfk afc cf sc ac as"
    # club-form abbreviations seen at Fortuna / Pinnacle (Kungalvs IK, NK Karlovac, HŠK Zrinjski,
    # CD Tenerife, Cruzeiro EC, CA Paranaense, Botafogo FR, Brondby BK)
    " ik if bk nk hsk cd ec ca fr".split()
)
# Fortuna appends the Brazilian state to club names ("Mirassol SP", "Fluminense RJ").
# Two-letter codes collide with real words ("Al Hilal"), so only a trailing one is dropped.
BR_STATES = frozenset("sp rj pr ba rs mg ce pe go pb rn mt ms df pa am ma pi se es al".split())
SYNONYMS = {"utd": "united"}
_INITIALS = re.compile(r"^(?:[a-z]\.)+$")
# Niké marks women's teams with "ž." ("Valerenga ž."); folded it would look like an initial.
_WOMEN_MARKS = {"ž.", "(ž)"}


def fold(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _words(token: str) -> list[str]:
    return [w for w in re.sub(r"[^a-z0-9]+", " ", token).split() if w]


def split_initials(name: str) -> tuple[list[str], list[str]]:
    """(name tokens without initials, initials) for 'Djokovic N.' style names.

    Niké's women marker "ž." becomes the token "zeny", not an initial.
    """
    tokens: list[str] = []
    initials: list[str] = []
    for raw in name.lower().split():
        if raw in _WOMEN_MARKS:
            tokens.append("zeny")
            continue
        folded = fold(raw)
        if _INITIALS.match(folded):
            initials.extend(folded.replace(".", ""))
        else:
            tokens.extend(SYNONYMS.get(w, w) for w in _words(folded))
    return tokens, initials


def _youth_number(tokens: list[str]) -> list[str]:
    """Niké writes youth teams as "Lecce 20": a trailing standalone 15..23 means u<N>.

    Zero-padded numbers ("Schalke 04") and other clubs numbers ("Hannover 96",
    "Bohemians 1905") are left alone.
    """
    if len(tokens) > 1:
        last = tokens[-1]
        if len(last) == 2 and last.isdigit() and not last.startswith("0") and 15 <= int(last) <= 23:
            return [*tokens[:-1], f"u{last}"]
    return tokens


@lru_cache(maxsize=65536)
def normalize_name(name: str) -> str:
    tokens, _ = split_initials(name)
    tokens = _youth_number(tokens)
    if len(tokens) > 1 and tokens[-1] in BR_STATES:
        tokens = tokens[:-1]
    kept = [t for t in tokens if t not in STOP_TOKENS]
    kept = kept or tokens
    core = [t for t in kept if not is_category_word(t)]
    joined = " ".join(core)
    english = COUNTRIES.get(joined) or ENGLISH_VARIANTS.get(joined)
    if english:  # whole core is a country: translate / unify, keep category words after it
        return " ".join([english, *(t for t in kept if is_category_word(t))])
    return " ".join(kept)


_WOMEN = {"w", "women", "zeny", "zien", "zena", "ladies"}
_RESERVE = {"b", "ii", "res", "reserves", "rezerva"}
_YOUTH_WORDS = {"juniors", "junior", "juniori", "juniorov", "jun", "dorast", "youth"}
_YOUTH_NUM = re.compile(r"^u\d{2}$")
# single letters ("Real Madrid B", "Manchester United W") are markers only as the last word;
# elsewhere they are abbreviations ("W-B/Scranton")
_LETTER_MARKS = {"w", "b"}


def is_category_word(w: str) -> bool:
    return w in _WOMEN or w in _RESERVE or w in _YOUTH_WORDS or bool(_YOUTH_NUM.match(w))


@lru_cache(maxsize=65536)
def category_tokens(name: str) -> frozenset[str]:
    """Women / reserve / youth markers of one team; dotted initials ("Sheffield W.") never count."""
    words = _youth_number(split_initials(name)[0])
    found: set[str] = set()
    for i, w in enumerate(words):
        if w in _LETTER_MARKS and i != len(words) - 1:
            continue
        if w in _WOMEN:
            found.add("women")
        elif w in _RESERVE:
            found.add("reserve")
        elif w in _YOUTH_WORDS:
            found.add("youth")
        elif _YOUTH_NUM.match(w):
            found.add(w)
    return frozenset(found)


_LEAGUE_WOMEN = {"women", "zeny", "zien", "ladies"}
# "primavera" (Italian U20 league), "mhl" (Russian junior hockey, Niké omits "junior")
_LEAGUE_YOUTH = _YOUTH_WORDS | {"primavera", "mhl"}


@lru_cache(maxsize=65536)
def league_categories(league: str) -> frozenset[str]:
    """Women / youth markers in a league name ("Nórsko ženy", "Extraliga U20", "ME 19 ženy")."""
    found: set[str] = set()
    for w in _words(fold(league)):
        if w in _LEAGUE_WOMEN:
            found.add("women")
        elif w in _LEAGUE_YOUTH or _YOUTH_NUM.match(w):
            found.add("youth")
        elif len(w) == 2 and w.isdigit() and not w.startswith("0") and 15 <= int(w) <= 23:
            found.add("youth")
    return frozenset(found)


@lru_cache(maxsize=65536)
def event_categories(home: str, away: str, league: str, sport: str) -> frozenset[str]:
    """Women / youth of a whole match, from its league and (except tennis) both team names.

    Pinnacle marks women only in the league ("Norway - Eliteserien Women"), Niké on each team
    ("Valerenga ž."), so a single team name is not enough. Youth is yes/no only: Niké's ages are
    unreliable ("AC Milan 20 – Como 19" is a U20 match). Reserve stays a per-team property.
    """
    found = set(league_categories(league))
    if sport != "tennis":  # player names carry no category ("Szabo B.")
        for team in (home, away):
            for c in category_tokens(team):
                if c == "women":
                    found.add("women")
                elif c != "reserve":
                    found.add("youth")
    return frozenset(found)
