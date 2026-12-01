import re
import unicodedata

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


def normalize_name(name: str) -> str:
    tokens, _ = split_initials(name)
    kept = [t for t in tokens if t not in STOP_TOKENS]
    return " ".join(kept or tokens)
