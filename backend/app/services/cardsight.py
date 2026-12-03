"""CardSight AI (https://api.cardsight.ai): the sports card catalog and eBay
sold prices behind the Sports section.

Free plan: 750 calls a month, 4 a second. A catalog search is one call, and
one pricing request covers up to 100 cards, so the whole collection
reprices in one or two calls. The app counts its own calls per calendar
month (app_state "cardsight_usage") and stops short of the limit.
CardSight's dashboard has the authoritative count, which also includes
calls made outside the app.

Terms (cardsight.ai/terms, Section 3): CardSight ids may be kept on your
records. Everything else (card details, prices, images) may only be cached
short-term and must be refreshed regularly. The daily refresh overwrites
each card's cached prices, so no price history is kept, and images are
only held in memory for a day.
"""

import asyncio
import re
import statistics
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from ..config import settings
from . import state_store


BASE_URL = "https://api.cardsight.ai"

MONTHLY_CALLS = 750
# The app stops making calls here, leaving room for calls it doesn't see
# (e.g. testing from CardSight's playground).
STOP_AT = 735
USAGE_KEY = "cardsight_usage"

# Prices are completed eBay auctions from the past year. CardSight returns
# at most 50 sales per card (the most recent, across raw and graded).
PRICING_PERIOD = "1y"
PRICING_LIMIT = 50
PRICING_BATCH = 100
# A grade's value is the median of its most recent sales, up to this many.
RECENT_SALES = 10

# Multi-card lots and sets aren't the price of one card.
LOT_TITLE = re.compile(
    r"\b(lots?|set of|complete set|team set|\d+\s*cards)\b", re.IGNORECASE
)

# Signed copies sell for far more than the card itself: "signed", "auto",
# "autographed", authentication (JSA, PSA/DNA, Beckett, COA), "inscribed",
# "in person". Shared with cardapi.
SIGNED_TITLE = re.compile(
    r"\b(signed|sgd|autograph(?:ed|s)?|autos?|jsa|coa|psa\s*/?\s*dna|"
    r"beckett\s+(?:authenticated|auth|bas)|bas\s+(?:coa|auth\w*)|inscribed|"
    r"in[\s-]person|ip)\b",
    re.IGNORECASE,
)

# Versions of a card, read from each sale's title (e.g. "1991 Topps Desert
# Shield Ken Griffey Jr. #790"). The base card and each version get their
# own raw and graded prices, and you say which one you own. A title only
# counts as a version your card isn't - so a sale naming "Tiffany" is the
# base card when your card's own set is "Topps Tiffany". Shared with
# cardapi; sports_versions describes each one.
#
# Named editions of the whole card, checked first.
EDITIONS = [
    ("Desert Shield", r"desert\s*shield"),
    ("Tiffany", r"\btiffany\b"),
    ("O-Pee-Chee", r"o[\s-]?pee[\s-]?chee|\bopc\b"),
    ("World of Baseball", r"world\s*of\s*baseball"),
]
ERROR = "Error / variation"
# A catalogued error or variation (e.g. 1990 Topps Frank Thomas "NNOF").
ERROR_TITLE = re.compile(
    r"\berrors?\b|\bvariations?\b|\bvariants?\b|\bvar\b|no\s*name|\bnnof\b|\b(?:un)?corrected\b",
    re.IGNORECASE,
)
# Parallels by name, most specific first; a sale gets the first that fits.
PARALLELS = [
    ("Gold Winner", r"gold\s*winners?"),
    ("Refractor", r"\brefractors?\b"),
    ("Members Only", r"members\s*only"),
    ("First Day Issue", r"first\s*day\s*issue"),
    ("Electric Diamond", r"electric\s*diamond"),
    ("Museum Collection", r"museum\s*collection"),
    ("Printing Plate", r"printing\s*plate"),
    ("1 of 1", r"\b1/1\b|\bone\s+of\s+one\b"),
    ("Gold", r"\bgold\b"),
    ("Silver", r"\bsilver\b"),
    ("Platinum", r"\bplatinum\b"),
    ("Black", r"\bblack\b[^/]{0,25}/\s*\d"),
    ("Rainbow", r"\brainbow\b"),
    ("Prizm", r"\bprizm\b"),
    ("Numbered", r"serial(?:ly)?\s*numbered|#['’]?d\b|numbered\s+to\b|(?:^|\s)/\d{1,4}\b"),
    ("Parallel", r"\bparallels?\b"),
]
EDITION_PATTERNS = [(label, re.compile(pattern, re.IGNORECASE)) for label, pattern in EDITIONS]
PARALLEL_PATTERNS = [(label, re.compile(pattern, re.IGNORECASE)) for label, pattern in PARALLELS]
# The order versions are offered in.
VERSION_LABELS = [label for label, _ in EDITIONS] + [ERROR] + [label for label, _ in PARALLELS]

# Not a version anyone collects as this card - proofs, minis, buybacks,
# other products sharing the number, inserts ("#3 of 15") - so never
# counted at all.
OTHER_PRODUCT = re.compile(
    r"(?:press|artist'?s?|printer'?s?)\s*proofs?|\bproofs?\b|\bsamples?\b|\bpromos?\b|"
    r"\bprototypes?\b|test\s*issue|\bminis?\b|\bjumbo\b|\boversized?\b|\bmicro\b|"
    r"\bstickers?\b|\bbox\s*bottoms?\b|\bbuy-?backs?\b|\brediscover\b|\bstamped\b|\bglossy\b|"
    r"\bchrome\b|\bheritage\b|\barchives\b|\bcanadian\b|\buncut\b|#\s*\d+\s+of\s+\d+\b",
    re.IGNORECASE,
)
# One copy's printing flaw (blank back, missing foil, miscut): not a
# version anyone else has, so never counted.
PRINT_FLAW = re.compile(
    r"blank\s*(?:back|front)|missing\s*(?:foil|ink|color|name)|\bno\s*(?:gold\s*|silver\s*)?foil\b|"
    r"\bmis-?cut\b|off[\s-]*cent(?:er|re)d?|\bink\s*(?:smear|transfer|spot|blob|error)|"
    r"wrong\s*back|\bmis-?prints?\b|print(?:ing)?\s*(?:defect|smear|flaw)|"
    r"double\s*(?:print|image|stamp)|\bcrimp(?:ed)?\b",
    re.IGNORECASE,
)
# Words that look like a version but describe the grade or the player:
# "Pop /34", "SGC Gold Label", "Gold Glove", "gold foil" (on many base
# cards), "Only 6000 printed".
NOT_A_VERSION = re.compile(
    r"\b(?:low\s+)?pop(?:ulation)?\b\.?\s*(?:report\s*)?[:#]?\s*/?\s*\d+(?:\s*(?:of|/)\s*\d+)?|"
    r"\b(?:gold|black)\s*label\b|\bgold\s*gloves?\b|\bsilver\s*sluggers?\b|"
    r"\bgold\s*(?:foil|stamp(?:ed|ing)?)\b|\bnone\s+graded\s+higher\b|"
    r"\bonly\s+[\d,]+k?\s+(?:printed|made|sets?)\b",
    re.IGNORECASE,
)
OTHER = "other"


def _parallel_name(text: str, own: str = "") -> str | None:
    for label, pattern in PARALLEL_PATTERNS:
        if pattern.search(text) and not pattern.search(own):
            return label
    return None


def version_of(title: str | None, own: str = "", parallel: str | None = None) -> str | None:
    """Which version a sale is: None for the base card, a VERSION_LABELS
    label (or CardSight's own parallel name), or OTHER (never counted).
    `own` is your card's name and set; `parallel` is CardSight's parallel
    tag, if it gave one."""
    title = title or ""
    for label, pattern in EDITION_PATTERNS:
        if pattern.search(title) and not pattern.search(own):
            return label
    if OTHER_PRODUCT.search(title) and not OTHER_PRODUCT.search(own):
        return OTHER
    if PRINT_FLAW.search(title):
        return OTHER

    words = NOT_A_VERSION.sub(" ", title)
    if ERROR_TITLE.search(words) and not ERROR_TITLE.search(own):
        return ERROR
    name = _parallel_name(words, own)
    if name:
        return name

    if parallel:
        # CardSight's tag: "Desert Shield", "Gold", "Black", ...
        for label, pattern in EDITION_PATTERNS:
            if pattern.search(parallel):
                return label
        return _parallel_name(parallel) or str(parallel).strip()[:40] or None
    return None


def is_variant_sale(title: str | None, own: str = "") -> bool:
    return version_of(title, own) is not None


# "Ken Griffey Jr." is "Ken Griffey, Jr." in the catalog, so a search that
# finds nothing is retried by surname without these.
NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}

# Stay under 4 requests a second.
MIN_SPACING_SECONDS = 0.3


class CardSightError(Exception):
    pass


class CardSightUnavailable(CardSightError):
    """No API key, or this month's calls are used up."""


def configured() -> bool:
    return bool(settings.cardsight_api_key)


def _month(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m")


def usage() -> dict[str, Any]:
    stored = state_store.get(USAGE_KEY) or {}
    month = _month()
    calls = int(stored.get("calls") or 0) if stored.get("month") == month else 0
    return {
        "month": month,
        "calls": calls,
        "limit": MONTHLY_CALLS,
        "remaining": max(0, MONTHLY_CALLS - calls),
    }


def _count_call() -> None:
    current = usage()
    state_store.set(USAGE_KEY, {"month": current["month"], "calls": current["calls"] + 1})


def _check_budget() -> None:
    if not configured():
        raise CardSightUnavailable(
            "Sports pricing isn't set up yet: add CARDSIGHT_API_KEY to the backend environment."
        )
    if usage()["calls"] >= STOP_AT:
        raise CardSightUnavailable(
            f"This month's CardSight calls are used up ({STOP_AT} of {MONTHLY_CALLS} "
            "kept for the app). Sports prices resume on the 1st."
        )


_lock = asyncio.Lock()
_last_call = 0.0


async def _request(method: str, path: str, **kwargs) -> httpx.Response:
    """One call to CardSight, paced under its rate limit and counted toward
    this month's calls. Retries twice after a 429."""
    global _last_call
    _check_budget()

    async with _lock:
        for attempt in range(3):
            wait = MIN_SPACING_SECONDS - (time.monotonic() - _last_call)
            if wait > 0:
                await asyncio.sleep(wait)

            try:
                async with httpx.AsyncClient(
                    base_url=BASE_URL,
                    timeout=45,
                    headers={"X-API-Key": settings.cardsight_api_key},
                ) as client:
                    response = await client.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                raise CardSightError(f"Couldn't reach CardSight: {exc}") from exc
            finally:
                _last_call = time.monotonic()

            if response.status_code == 429 and attempt < 2:
                try:
                    retry_after = float(response.headers.get("Retry-After") or 1)
                except ValueError:
                    retry_after = 1.0
                await asyncio.sleep(min(max(retry_after, 0.5), 10))
                continue

            break

    if response.status_code != 429:
        _count_call()

    if response.status_code in (401, 403):
        raise CardSightError("CardSight rejected the API key (check CARDSIGHT_API_KEY).")
    if response.status_code == 429:
        raise CardSightError("CardSight is rate limiting requests; try again in a minute.")
    if response.status_code >= 400 and response.status_code != 404:
        raise CardSightError(f"CardSight returned HTTP {response.status_code}.")

    return response


def _words(text: str | None) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


LEAGUES = ("MLB", "NFL", "NBA", "NHL")


def league(attributes: list[str] | None) -> str | None:
    """The league from a team attribute, e.g. "MLB-KCR" -> "MLB", or a bare
    league (a card you added by hand)."""
    for attribute in attributes or []:
        if str(attribute) in LEAGUES:
            return str(attribute)
        match = re.fullmatch(r"([A-Z]{2,5})-[A-Z0-9]{2,5}", str(attribute))
        if match:
            return match.group(1)
    return None


def normalize_card(card: dict[str, Any]) -> dict[str, Any]:
    """A catalog card (GET /v1/catalog/cards) as the app uses it."""
    attributes = [str(a) for a in card.get("attributes") or []]
    return {
        "cardsight_id": card["id"],
        "name": card.get("name") or "Card",
        "number": card.get("number"),
        "year": card.get("releaseYear"),
        "release_name": card.get("releaseName"),
        "set_name": card.get("setName"),
        "attributes": attributes,
        "league": league(attributes),
    }


def _number_key(number: str | None) -> tuple[int, str]:
    digits = re.match(r"\d+", number or "")
    return (int(digits.group()) if digits else 10**9, number or "")


async def _catalog(params: dict[str, Any]) -> list[dict[str, Any]]:
    response = await _request("GET", "/v1/catalog/cards", params=params)
    if response.status_code == 404:
        return []
    return response.json().get("cards") or []


async def search_cards(
    name: str,
    year: str | None = None,
    number: str | None = None,
    set_query: str | None = None,
) -> list[dict[str, Any]]:
    """Base cards matching a player (one call, two if the name needs a
    retry). `set_query` (e.g. "stadium club") ranks matching releases first
    without another call."""
    params: dict[str, Any] = {"name": name.strip(), "take": 100}
    if year:
        params["year"] = year.strip()
    if number:
        params["number"] = number.strip().lstrip("#").strip()

    cards = await _catalog(params)

    if not cards:
        # Words as typed, so the retry keeps their capitals.
        typed = re.findall(r"[A-Za-z0-9]+", name)
        words = [word for word in typed if word.lower() not in NAME_SUFFIXES]
        if words and len(words) < len(typed) or len(words) > 1:
            retried = await _catalog({**params, "name": words[-1]})
            wanted = {word.lower() for word in words}
            cards = [
                card for card in retried
                if wanted <= set(_words(card.get("name")))
            ]

    results = [normalize_card(card) for card in cards if card.get("id")]

    set_words = set(_words(set_query))

    def set_match(card: dict[str, Any]) -> bool:
        if not set_words:
            return True
        text = " ".join(
            str(card.get(key) or "") for key in ("year", "release_name", "set_name")
        )
        return set_words <= set(_words(text))

    results.sort(
        key=lambda card: (
            not set_match(card),
            card.get("year") or "",
            (card.get("release_name") or "").lower(),
            (card.get("set_name") or "").lower() != "base set",
            (card.get("set_name") or "").lower(),
            _number_key(card.get("number")),
        )
    )
    return results


def grade_key(company: str | None, grade_value: Any) -> str:
    """("PSA", "10") -> "PSA_10"; ("BGS", "9.5") -> "BGS_9.5"."""
    value = str(grade_value).strip()
    if value.endswith(".0"):
        value = value[:-2]
    return f"{(company or '').strip().upper()}_{value}"


def _single_sales(records: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Sales of one copy at its own price: not lots or signed copies."""
    return [
        record for record in records or []
        if isinstance(record.get("price"), (int, float))
        and record["price"] > 0
        and not LOT_TITLE.search(record.get("title") or "")
        and not SIGNED_TITLE.search(record.get("title") or "")
    ]


def _grade_summary(sales: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not sales:
        return None

    sales = sorted(sales, key=lambda record: record.get("date") or "", reverse=True)
    recent = sales[:RECENT_SALES]
    return {
        "value": round(statistics.median(record["price"] for record in recent), 2),
        "sales": len(sales),
        "used": len(recent),
        "last_sale": sales[0].get("date"),
        "recent": [
            {"price": record["price"], "date": record.get("date"), "url": record.get("url")}
            for record in sales[:5]
        ],
    }


def summarize(data: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """One card's pricing response (POST /v1/pricing/ results[].data) as the
    app caches it: each grade's value (median of its recent auction sales)
    for the base card, and the same for each version found in the sale
    titles ("variants"), a photo from a raw base sale, and the card details
    to refresh."""
    card = data.get("card") or {}
    card_set = card.get("set") or {}
    own = " ".join(
        str(part) for part in (card.get("name"), card_set.get("release"), card_set.get("name")) if part
    )

    # (version, grade) -> sales; version None is the base card.
    buckets: dict[tuple[str | None, str], list[dict[str, Any]]] = {}

    def add(records, grade):
        for record in _single_sales(records):
            version = version_of(record.get("title"), own, record.get("parallel_name") or record.get("parallel_id"))
            if version != OTHER:
                buckets.setdefault((version, grade), []).append(record)

    add((data.get("raw") or {}).get("records"), "RAW")
    for company in data.get("graded") or []:
        for grade in company.get("grades") or []:
            add(grade.get("records"), grade_key(company.get("company_name"), grade.get("grade_value")))

    grades: dict[str, Any] = {}
    variants: dict[str, Any] = {}
    for (version, grade), sales in buckets.items():
        summary = _grade_summary(sales)
        if version is None:
            grades[grade] = summary
        else:
            variants.setdefault(version, {"grades": {}})["grades"][grade] = summary

    photo = next(
        (
            record.get("image_url")
            for record in sorted(buckets.get((None, "RAW"), []), key=lambda r: r.get("date") or "", reverse=True)
            if record.get("image_url")
        ),
        None,
    )

    return {
        "card": {
            "name": card.get("name"),
            "number": card.get("number"),
            "year": card_set.get("year"),
            "release_name": card_set.get("release"),
            "set_name": card_set.get("name"),
        },
        "grades": grades,
        "variants": variants,
        "photo_url": photo,
        "last_sale_date": (data.get("meta") or {}).get("last_sale_date"),
        "period": PRICING_PERIOD,
        "priced_at": (now or datetime.now(timezone.utc)).isoformat(),
    }


async def get_prices(cardsight_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Price summaries by CardSight id, one call per 100 cards. Cards
    CardSight couldn't price are left out."""
    summaries: dict[str, dict[str, Any]] = {}
    ids = list(dict.fromkeys(cardsight_ids))

    for start in range(0, len(ids), PRICING_BATCH):
        response = await _request(
            "POST",
            "/v1/pricing/",
            json={
                "card_ids": ids[start:start + PRICING_BATCH],
                "period": PRICING_PERIOD,
                "listing_type": "auction",
                "limit": PRICING_LIMIT,
            },
        )
        if response.status_code == 404:
            continue

        for result in response.json().get("results") or []:
            if result.get("success") and result.get("data") and result.get("card_id"):
                summaries[result["card_id"]] = summarize(result["data"])

    return summaries


async def get_image(cardsight_id: str) -> tuple[bytes, str] | None:
    """A card's catalog image (JPEG), or None if CardSight has none."""
    response = await _request(
        "GET", f"/v1/images/cards/{cardsight_id}", params={"format": "raw"}
    )
    if response.status_code == 404 or not response.content:
        return None
    return response.content, response.headers.get("content-type") or "image/jpeg"
