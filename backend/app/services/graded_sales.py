"""PSA prices for Pokémon cards from recent sales (The Card API): what your
graded cards are worth, and the PSA 9 / PSA 10 prices Grading
Opportunities compares raw cards with.

A sale counts for a card only when its title names the card's Pokémon and
its number (159/156, #159, TG12 - never 14/132 for a #132), is in the
card's language (Japanese or not) and variant (Reverse Holo, 1st Edition),
and is PSA-graded with a confirmed price. Each grade's price is the median
of its most recent sales (up to 10), from the last 30 days.

As with sports cards, The Card API's sales are only read in memory: the app
keeps each grade's price and how many sales it came from, never the sales.
"""

import re
import statistics
from typing import Any

import httpx

from ..config import settings
from . import cardapi


# Grades a sale can count for.
GRADES = ("PSA_7", "PSA_8", "PSA_9", "PSA_10")
# A grade with fewer recent sales than this isn't priced from them alone;
# Refresh Graded Cards blends them into your current price instead (blend).
MIN_SALES = 2
# In a blend, your current price counts as this many sales: one new sale
# moves it a quarter of the way.
BLEND_WEIGHT = 3
# A sale under a third or over 3x your current price is left out of a blend
# (usually another card or variant that slipped through).
BLEND_RANGE = 3.0
RECENT_SALES = 10
SALES_PER_SEARCH = 50

# Words in card names that aren't the Pokémon (or trainer) itself.
NAME_NOISE = {
    "ex", "gx", "v", "vmax", "vstar", "break", "lv", "x", "prime", "legend",
    "star", "tag", "team", "radiant", "shining", "dark", "light", "mega",
}
OTHER_LANGUAGES = re.compile(r"\b(japanese|japan|jpn|jp|korean|kor|chinese|chn|thai|indonesian)\b", re.I)
JAPANESE = re.compile(r"\b(japanese|japan|jpn|jp)\b", re.I)
REVERSE = re.compile(r"\breverse\b|\brev\s*holo\b", re.I)
FIRST_EDITION = re.compile(r"\b1st\b|\bfirst\s+edition\b", re.I)
NOT_THE_CARD = re.compile(
    r"\b(proxy|proxies|orica|replica|fake|fan\s*art|metal|custom|sticker|jumbo|oversized?)\b", re.I
)
# PSA's qualifiers (off-center, marks, stains...) sell for less.
QUALIFIED = re.compile(r"\bpsa\s*\d{1,2}\s*\(?\s*(oc|mk|st|pd|mc|of)\b", re.I)
GRADED_TITLE = re.compile(r"\bPSA\s*(?:GEM\s*MT\s*|GEM\s*MINT\s*|MINT\s*|NM-MT\s*)?(10|[1-9])\b", re.I)
# A card number in a title: 159/156, #159, TG12/TG30, 120/SV-P, 043.
TITLE_NUMBER = re.compile(r"(?<![\w/])#?\s?([a-z]{0,4}\d{1,4}[a-z]?)(?:\s*/\s*([a-z0-9-]{1,8}))?(?![\w/])", re.I)


def _words(text: str | None) -> list[str]:
    return re.findall(r"[a-z0-9é]+", (text or "").lower().replace("’", "'").replace("'s", ""))


def is_japanese(card: dict[str, Any]) -> bool:
    return "(japanese)" in (card.get("name") or "").lower()


def subject(card: dict[str, Any]) -> list[str]:
    """The words naming the card's Pokémon or trainer: "Origin Forme Dialga
    V (Alternate Full Art)" -> ["dialga"], "Ho-Oh V" -> ["ho", "oh"]."""
    name = re.sub(r"\(.*?\)", " ", card.get("name") or "")
    name = re.split(r"\s+-\s+", name)[0]
    # "Ho-Oh", "Porygon-Z" stay one name.
    parts = [part for part in name.split() if part.lower().strip(".") not in NAME_NOISE]
    if not parts:
        return []
    return _words(parts[-1])


def _plain(number: str | None) -> str:
    """A number's comparable form: 086 -> 86, TG012 -> tg12."""
    match = re.fullmatch(r"([a-z-]*)0*(\d+)([a-z]?)", (number or "").strip().lower())
    return f"{match.group(1)}{match.group(2)}{match.group(3)}" if match else (number or "").strip().lower()


def card_number(card: dict[str, Any]) -> tuple[str, str | None] | None:
    """(number, set total) - "159/156" -> ("159", "156"), "043" -> ("043", None)."""
    number = (card.get("card_number") or "").strip().lstrip("#")
    if not number:
        return None
    own, _, total = number.partition("/")
    return own.strip(), (total.strip() or None)


def queries(card: dict[str, Any]) -> list[str]:
    """Title searches for the card's PSA sales. The Card API matches numbers
    exactly as written, so "086" and "86" are both tried."""
    words = subject(card)
    number = card_number(card)
    if not words or number is None:
        return []
    own = number[0].lower()
    forms = [own] + ([_plain(own)] if _plain(own) != own else [])
    return [" ".join([*words, form, "psa"]) for form in forms]


def _numbers_in(title: str) -> list[tuple[str, str | None]]:
    return [(match.group(1), match.group(2)) for match in TITLE_NUMBER.finditer(title)]


def _has_number(title: str, card: dict[str, Any]) -> bool:
    own, total = card_number(card) or (None, None)
    if own is None:
        return False
    for number, their_total in _numbers_in(title):
        if _plain(number) != _plain(own):
            continue
        if their_total is None or total is None or _plain(their_total) == _plain(total):
            return True
    return False


def grade_of(record: dict[str, Any]) -> str | None:
    """"PSA_10" for a PSA 10 sale; None for any other grader, a qualified
    grade or a raw card."""
    title = record.get("title") or ""
    if QUALIFIED.search(title):
        return None

    grader = (record.get("grader") or "").strip().upper()
    grade = str(record.get("grade") or "").strip()
    if grade.endswith(".0"):
        grade = grade[:-2]
    if not grader or not grade:
        found = GRADED_TITLE.search(title)
        if not found:
            return None
        grader, grade = "PSA", found.group(1)

    key = f"{grader}_{grade}"
    return key if grader == "PSA" and key in GRADES else None


def matches(record: dict[str, Any], card: dict[str, Any]) -> bool:
    """The sale is this card, as described in the module docstring."""
    title = record.get("title") or ""
    if not title or cardapi.EXCLUDED_TITLE.search(title) or NOT_THE_CARD.search(title):
        return False
    if cardapi.is_signed(record):
        return False

    words = set(_words(title))
    if not all(word in words for word in subject(card)):
        return False
    if not _has_number(title, card):
        return False

    if is_japanese(card):
        if not JAPANESE.search(title):
            return False
    elif OTHER_LANGUAGES.search(title):
        return False

    variant = card.get("variant") or ""
    if (variant == "Reverse_Holofoil") != bool(REVERSE.search(title)):
        return False
    if variant.startswith("1st_Edition") != bool(FIRST_EDITION.search(title)):
        return False

    return True


def summarize(records: list[dict[str, Any]], card: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each PSA grade's price from the card's matching sales: {"PSA_10":
    {"value", "sales", "used", "last_sale", "recent"}}, "recent" being
    the sales it came from ({"price", "date"}, newest first; never saved).
    Every grade with a sale is there; only those with MIN_SALES or more are
    priced (see priced)."""
    by_grade: dict[str, list[dict[str, Any]]] = {}
    seen = set()
    for record in records:
        price = record.get("price")
        if not record.get("price_confirmed") or not isinstance(price, (int, float)) or price <= 0:
            continue
        key = record.get("id") or (record.get("title"), record.get("sale_date"), price)
        if key in seen:
            continue
        seen.add(key)

        grade = grade_of(record)
        if grade and matches(record, card):
            by_grade.setdefault(grade, []).append(record)

    result = {}
    for grade, sales in by_grade.items():
        sales.sort(key=lambda record: record.get("sold_at") or record.get("sale_date") or "", reverse=True)
        recent = sales[:RECENT_SALES]
        result[grade] = {
            "value": round(statistics.median(record["price"] for record in recent), 2),
            "sales": len(sales),
            "used": len(recent),
            "last_sale": recent[0].get("sold_at") or recent[0].get("sale_date"),
            "recent": [
                {"price": record["price"], "date": _sale_day(record)} for record in recent
            ],
        }
    return result


def _sale_day(record: dict[str, Any]) -> str | None:
    return (record.get("sold_at") or record.get("sale_date") or "")[:10] or None


def blend(current: float | None, found: dict[str, Any] | None, after: str | None) -> dict[str, Any] | None:
    """Your current price with the grade's sales since `after` (a date,
    YYYY-MM-DD; None for all of them) averaged in, your price counting as
    BLEND_WEIGHT sales - for a grade with too few recent sales to price on
    their own. None when there are no new sales to add (or no price to add
    them to), so the price stays as it is."""
    if not current or not found:
        return None

    new = [
        sale for sale in found.get("recent") or []
        if sale["date"] and (after is None or sale["date"] > after[:10])
        and current / BLEND_RANGE <= sale["price"] <= current * BLEND_RANGE
    ]
    if not new:
        return None

    total = current * BLEND_WEIGHT + sum(sale["price"] for sale in new)
    return {
        "value": round(total / (BLEND_WEIGHT + len(new)), 2),
        "sales": len(new),
        "used": len(new),
        "last_sale": max(sale["date"] for sale in new),
        "blended": True,
    }


def priced(summary: dict[str, Any] | None, grade: str) -> dict[str, Any] | None:
    found = (summary or {}).get(grade)
    return found if found and found["sales"] >= MIN_SALES else None


def describe(summary: dict[str, Any] | None, grade: str) -> str:
    """Why a grade has no price, for sync notes."""
    found = (summary or {}).get(grade)
    label = grade.replace("_", " ")
    if not found:
        return f"No {label} sales in the last 30 days."
    return f"Only {found['sales']} {label} sale in the last 30 days (needs {MIN_SALES})."


async def look_up(cards: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Each card's PSA prices (summarize) by card id, until The Card API's
    daily allowance runs low. Returns them and why it stopped early, if it
    did. Cards that can't be searched for (no number) are left out."""
    if not cardapi.configured():
        return {}, "CARDAPI_KEY isn't set."

    results: dict[str, dict[str, Any]] = {}
    async with httpx.AsyncClient(
        base_url=cardapi.BASE_URL,
        timeout=30,
        headers={"x-market-api-key": settings.cardapi_key},
    ) as client:
        for card in cards:
            searches = queries(card)
            if not searches:
                continue
            records: list[dict[str, Any]] = []
            try:
                for query in searches:
                    records += await cardapi.search_sales(
                        client, query, category=None, limit=SALES_PER_SEARCH
                    )
            except cardapi.CardApiError as exc:
                return results, str(exc)
            results[card["id"]] = summarize(records, card)

    return results, None
