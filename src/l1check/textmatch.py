"""Comparing what two documents say.

UCP 600 art. 14(d) does not ask for identical data, only data that does not conflict. A spelling slip
that leaves the meaning alone is not a discrepancy (ISBP 745 A23), but a different model number is. So a
comparison has four possible answers instead of two.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from enum import StrEnum

from rapidfuzz.distance import OSA

from .parsing.values import parse_number


class Match(StrEnum):
    SAME = "same"
    TYPO = "typo"
    DIFFERENT = "different"


@dataclass
class Comparison:
    match: Match
    missing: list[str] = field(default_factory=list)
    typos: list[tuple[str, str]] = field(default_factory=list)


# Abbreviations ISBP 745 A1 treats as interchangeable with the full word, plus everyday trade ones.
_ABBREVIATIONS = {
    "LIMITED": "LTD", "COMPANY": "CO", "CORPORATION": "CORP", "INCORPORATED": "INC", "PRIVATE": "PVT",
    "PTE": "PVT", "INTERNATIONAL": "INTL", "INT'L": "INTL", "INDUSTRY": "IND", "INDUSTRIES": "IND",
    "INDS": "IND", "MANUFACTURER": "MFR", "MANUFACTURERS": "MFR", "MANUFACTURING": "MFG",
    "KILOS": "KG", "KILO": "KG", "KGS": "KG", "KOS": "KG", "KILOGRAMS": "KG", "MTS": "MT", "TONS": "MT",
    "TONNES": "MT", "TON": "MT", "PIECES": "PCS", "PIECE": "PCS", "PC": "PCS", "CARTONS": "CTN",
    "CARTON": "CTN", "CTNS": "CTN", "STREET": "ST", "ROAD": "RD", "AVENUE": "AVE", "BUILDING": "BLDG",
    "NUMBER": "NO", "AND": "&", "BROTHERS": "BROS", "TRADING": "TRDG", "ENTERPRISES": "ENTERPRISE",
}  # fmt: skip


def fold(text: str) -> str:
    t = unicodedata.normalize("NFKD", text)
    return "".join(c for c in t if not unicodedata.combining(c)).upper()


def tokens(text: str) -> list[str]:
    t = fold(text).replace("INT'L", "INTL")
    t = re.sub(r"\bM/S\b\.?|\bMESSRS\b\.?", " ", t)
    t = re.sub(r"\(\s*(PVT|PRIVATE|PTE)\s*\)", r"\1", t)
    t = re.sub(r"(?<=\d)[ ](?=\d{3}\b)", "", t)
    # Dots inside acronyms (L.L.C.) vanish; decimal points stay.
    t = re.sub(r"\b([A-Z])\.(?=[A-Z]\b)", r"\1", t)
    out = []
    for raw in re.findall(r"&|[A-Z0-9][A-Z0-9.,\-/']*", t):
        for part in re.split(r"(?<=[A-Z])[-/]|[-/](?=[A-Z])", raw) if not re.search(r"\d", raw) else [raw]:
            tok = part.strip(".,-/'")
            if not tok:
                continue
            if re.fullmatch(r"[\d.,]+", tok) and (n := parse_number(tok)) is not None:
                tok = f"{n.normalize():f}"
            out.append(_ABBREVIATIONS.get(tok, tok))
    # 1000KG and 1000 KG are the same two tokens
    split: list[str] = []
    for tok in out:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)(KGS?|MTS?|PCS|CTNS?|SETS|LBS?)", tok)
        split += [m[1], _ABBREVIATIONS.get(m[2], m[2])] if m else [tok]
    return split


def normalize(text: str) -> str:
    return " ".join(tokens(text))


def compact(text: str) -> str:
    """Reference numbers compare without spaces or punctuation."""
    return re.sub(r"[^A-Z0-9]", "", fold(text))


def is_typo(a: str, b: str) -> bool:
    """Close enough to be a slip, never for anything containing a digit."""
    if a == b or re.search(r"\d", a + b):
        return False
    shortest = min(len(a), len(b))
    if shortest < 4:
        return False
    return OSA.distance(a, b) <= (2 if shortest >= 8 else 1)


def same_reference(a: str, b: str) -> bool:
    return bool(compact(a)) and compact(a) == compact(b)


_NOISE = {"OF", "THE", "A", "AN", "&", "AS", "PER", "IN", "ON", "FOR", "TO", "WITH", "BY", "AT", "EACH", "NO"}


def find_words(wanted: str, within: str, ignore: set[str] | None = None) -> Comparison:
    """Is every word of ``wanted`` somewhere in ``within``? Order does not matter."""
    skip = _NOISE | (ignore or set())
    have = tokens(within)
    have_set = set(have)
    missing, typos = [], []
    for tok in dict.fromkeys(tokens(wanted)):
        if tok in skip or tok in have_set:
            continue
        # Singular and plural say the same thing.
        if {tok + "S", tok + "ES", tok.removesuffix("S"), tok.removesuffix("ES")} & have_set:
            continue
        near = next((h for h in have if is_typo(tok, h)), None)
        if near:
            typos.append((tok, near))
        else:
            missing.append(tok)
    match = Match.DIFFERENT if missing else Match.TYPO if typos else Match.SAME
    return Comparison(match, missing, typos)


def stands_together(wanted: str, within: str, ignore: set[str] | None = None) -> bool:
    """Do the words of ``wanted`` appear as one statement, or are they just scattered over the page?"""
    skip = _NOISE | (ignore or set())
    need = [t for t in dict.fromkeys(tokens(wanted)) if t not in skip]
    if len(need) < 2:
        return True
    hits: list[tuple[int, int]] = []
    for pos, tok in enumerate(tokens(within)):
        for n, want in enumerate(need):
            if tok == want or tok.removesuffix("S") == want.removesuffix("S") or is_typo(tok, want):
                hits.append((pos, n))
    span = 2 * len(tokens(wanted)) + 8
    return any(len({n for pos, n in hits[i:] if pos - start < span}) == len(need) for i, (start, _) in enumerate(hits))


def contains_phrase(phrase: str, text: str) -> bool:
    return f" {normalize(phrase)} " in f" {normalize(text)} "


# --- parties -----------------------------------------------------------------------------------------


def _prefix_match(name: list[str], other: list[str]) -> Comparison:
    if len(other) < len(name):
        return Comparison(Match.DIFFERENT, missing=name[len(other) :])
    typos = []
    for a, b in zip(name, other, strict=False):
        if a == b:
            continue
        if is_typo(a, b):
            typos.append((a, b))
        else:
            return Comparison(Match.DIFFERENT, missing=[a])
    return Comparison(Match.TYPO if typos else Match.SAME, typos=typos)


def party_name(text: str) -> str:
    """The name part of a name-and-address block."""
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    if not lines:
        return ""
    if len(lines) == 1:
        first = re.split(r",(?!\s*(?:LTD|LIMITED|INC|LLC|CO\b|CORP|S\.?A|GMBH|PVT|PTE))", lines[0], flags=re.I)[0]
        return first.strip()
    name = lines[0]
    # SWIFT wraps at 35 characters, so a very long first line may carry on into the second.
    if len(name) >= 33 and not re.search(r"\b(LTD|LIMITED|INC|LLC|CORP|CO|GMBH|SA|BV)\b\.?$", name, re.I):
        name = f"{name} {lines[1]}"
    return name


def compare_party(expected: str, found: str) -> Comparison:
    """Compare names only. Addresses may differ (art. 14(j)); countries are compared separately."""
    want, got = tokens(party_name(expected)), tokens(found)
    if not want or not got:
        return Comparison(Match.DIFFERENT, missing=want)
    result = _prefix_match(want, got)
    if result.match is Match.DIFFERENT:
        return result
    extra = tokens(party_name(found))[len(want) :]
    known = set(tokens(expected))
    unexplained = [t for t in extra if t not in known]
    if unexplained:
        return Comparison(Match.TYPO, typos=[("", " ".join(unexplained))])
    return result


_COUNTRIES = """AFGHANISTAN|ALBANIA|ALGERIA|ANGOLA|ARGENTINA|ARMENIA|AUSTRALIA|AUSTRIA|AZERBAIJAN|BAHRAIN|
BANGLADESH|BELARUS|BELGIUM|BENIN|BHUTAN|BOLIVIA|BOTSWANA|BRAZIL|BRUNEI|BULGARIA|BURKINA FASO|CAMBODIA|
CAMEROON|CANADA|CHAD|CHILE|COLOMBIA|COSTA RICA|CROATIA|CUBA|CYPRUS|DENMARK|DJIBOUTI|DOMINICAN REPUBLIC|
ECUADOR|EGYPT|EL SALVADOR|ERITREA|ESTONIA|ETHIOPIA|FIJI|FINLAND|FRANCE|GABON|GAMBIA|GEORGIA|GERMANY|GHANA|
GREECE|GUATEMALA|GUINEA|GUYANA|HAITI|HONDURAS|HONG KONG|HUNGARY|ICELAND|INDIA|INDONESIA|IRAN|IRAQ|IRELAND|
ISRAEL|ITALY|IVORY COAST|JAMAICA|JAPAN|JORDAN|KAZAKHSTAN|KENYA|KUWAIT|KYRGYZSTAN|LAOS|LATVIA|LEBANON|LIBERIA|
LIBYA|LITHUANIA|LUXEMBOURG|MACAU|MADAGASCAR|MALAWI|MALAYSIA|MALDIVES|MALI|MALTA|MAURITANIA|MAURITIUS|MEXICO|
MOLDOVA|MONGOLIA|MOROCCO|MOZAMBIQUE|MYANMAR|NAMIBIA|NEPAL|NETHERLANDS|NEW ZEALAND|NICARAGUA|NIGER|NIGERIA|
NORWAY|OMAN|PAKISTAN|PALESTINE|PANAMA|PARAGUAY|PERU|PHILIPPINES|POLAND|PORTUGAL|QATAR|ROMANIA|RUSSIA|RWANDA|
SAUDI ARABIA|SENEGAL|SERBIA|SIERRA LEONE|SINGAPORE|SLOVAKIA|SLOVENIA|SOMALIA|SOUTH AFRICA|SPAIN|SRI LANKA|
SUDAN|SWEDEN|SWITZERLAND|SYRIA|TAIWAN|TAJIKISTAN|TANZANIA|THAILAND|TOGO|TUNISIA|TURKMENISTAN|UGANDA|UKRAINE|
URUGUAY|UZBEKISTAN|VENEZUELA|VIETNAM|YEMEN|ZAMBIA|ZIMBABWE""".replace("\n", "").split("|")
_COUNTRY_ALIASES = {
    "UNITED STATES OF AMERICA": "USA", "UNITED STATES": "USA", "USA": "USA", "U.S.A": "USA",
    "UNITED KINGDOM": "UK", "GREAT BRITAIN": "UK", "ENGLAND": "UK", "SCOTLAND": "UK", "U.K": "UK", "UK": "UK",
    "UNITED ARAB EMIRATES": "UAE", "U.A.E": "UAE", "UAE": "UAE",
    "PEOPLES REPUBLIC OF CHINA": "CHINA", "P.R. CHINA": "CHINA", "P.R.CHINA": "CHINA", "CHINA": "CHINA",
    "TURKEY": "TURKIYE", "TURKIYE": "TURKIYE", "KINGDOM OF SAUDI ARABIA": "SAUDI ARABIA", "K.S.A": "SAUDI ARABIA",
    "KSA": "SAUDI ARABIA", "SOUTH KOREA": "SOUTH KOREA", "REPUBLIC OF KOREA": "SOUTH KOREA",
    "KOREA": "SOUTH KOREA", "VIET NAM": "VIETNAM", "CZECH REPUBLIC": "CZECHIA", "CZECHIA": "CZECHIA",
    "HOLLAND": "NETHERLANDS", "THE NETHERLANDS": "NETHERLANDS", "COTE DIVOIRE": "IVORY COAST",
}  # fmt: skip
_COUNTRY_LOOKUP = {**{c: c for c in _COUNTRIES}, **_COUNTRY_ALIASES}
_COUNTRY_RE = re.compile(
    r"(?<![A-Z])(" + "|".join(re.escape(c) for c in sorted(_COUNTRY_LOOKUP, key=len, reverse=True)) + r")(?![A-Z])"
)


def find_country(text: str) -> str | None:
    """The last country named in an address."""
    t = fold(text).replace("'", "").replace("’", "")
    # "NEW TAIWAN" or a street called "India Road" would mislead, so the last mention wins.
    hits = _COUNTRY_RE.findall(re.sub(r"\s+", " ", t))
    return _COUNTRY_LOOKUP[hits[-1]] if hits else None


# --- places ------------------------------------------------------------------------------------------

_PLACE_NOISE = {
    "PORT", "SEAPORT", "SEA", "AIRPORT", "INTL", "OF", "THE", "CITY", "TERMINAL", "HARBOUR", "HARBOR",
    "BY", "VESSEL", "AIR",
}  # fmt: skip


def place_is_range(text: str) -> bool:
    """ "ANY CHINESE PORT" cannot be matched by comparing words."""
    return bool(re.search(r"\bANY\b|\bPORTS\b|\bMAIN PORT\b|\bAIRPORTS\b", fold(text)))


def _place_words(text: str) -> list[str]:
    t = re.sub(r"\([^)]*\)", " ", fold(text))
    country = _COUNTRY_RE.sub(" ", t)
    words = [w for w in tokens(country) if w not in _PLACE_NOISE]
    # A place that is also a country (Singapore, Hong Kong) keeps its name.
    return words or [w for w in tokens(t) if w not in _PLACE_NOISE]


def compare_place(expected: str, found: str) -> Comparison:
    got = _place_words(found)
    best = Comparison(Match.DIFFERENT, missing=_place_words(expected))
    want_country, got_country = find_country(expected), find_country(found)
    for option in re.split(r"\s+OR\s+|\s*/\s*", fold(expected)):
        want = _place_words(option)
        if not want or not got:
            continue
        shorter, longer = (want, got) if len(want) <= len(got) else (got, want)
        typos = []
        for w in shorter:
            if w in longer:
                continue
            near = next((g for g in longer if is_typo(w, g)), None)
            if near is None:
                break
            typos.append((w, near))
        else:
            result = Comparison(Match.TYPO if typos else Match.SAME, typos=typos)
            if result.match is Match.SAME:
                best = result
                break
            best = result
    if best.match is not Match.DIFFERENT and want_country and got_country and want_country != got_country:
        return Comparison(Match.DIFFERENT, missing=[want_country])
    return best
