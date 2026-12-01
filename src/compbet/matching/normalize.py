import re
import unicodedata

from compbet.matching.countries import COUNTRIES

STOP_TOKENS = frozenset("fc fk sk hc hk mfk afc cf sc ac as".split())
SYNONYMS = {"utd": "united"}
_INITIALS = re.compile(r"^(?:[a-z]\.)+$")


def _fold(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _words(token: str) -> list[str]:
    return [w for w in re.sub(r"[^a-z0-9]+", " ", token).split() if w]


def split_initials(name: str) -> tuple[list[str], list[str]]:
    """(name tokens without initials, initials) for 'Djokovic N.' style names."""
    tokens: list[str] = []
    initials: list[str] = []
    for raw in _fold(name).split():
        if _INITIALS.match(raw):
            initials.extend(raw.replace(".", ""))
        else:
            tokens.extend(SYNONYMS.get(w, w) for w in _words(raw))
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


def normalize_name(name: str) -> str:
    tokens, _ = split_initials(name)
    tokens = _youth_number(tokens)
    kept = [t for t in tokens if t not in STOP_TOKENS]
    kept = kept or tokens
    core = [t for t in kept if not is_category_word(t)]
    english = COUNTRIES.get(" ".join(core))
    if english:  # whole core is a country: translate, keep category words after it
        return " ".join([english, *(t for t in kept if is_category_word(t))])
    return " ".join(kept)


_WOMEN = {"w", "women", "zeny", "zien", "zena", "ladies"}
_RESERVE = {"b", "ii", "res", "reserves", "rezerva"}
_YOUTH_WORDS = {"juniors", "junior", "dorast", "youth"}
_YOUTH_NUM = re.compile(r"^u\d{2}$")


def is_category_word(w: str) -> bool:
    return w in _WOMEN or w in _RESERVE or w in _YOUTH_WORDS or bool(_YOUTH_NUM.match(w))


def category_tokens(name: str) -> frozenset[str]:
    """Women / reserve / youth markers; differing sets mean different teams."""
    found: set[str] = set()
    for w in _youth_number(_words(_fold(name))):
        if w in _WOMEN:
            found.add("women")
        elif w in _RESERVE:
            found.add("reserve")
        elif w in _YOUTH_WORDS:
            found.add("youth")
        elif _YOUTH_NUM.match(w):
            found.add(w)
    return frozenset(found)
