"""PSA prices for the Pokémon cards you own graded, from PokemonPriceTracker
(https://www.pokemonpricetracker.com): completed eBay and Fanatics Collect
sales, by grade, from roughly the last 90 days.

Free plan: 100 credits a day (reset at 00:00 UTC), for personal use. A card
with its graded sales costs 2 credits, and one lookup covers every grade.
Cards are looked up by their TCGPlayer product, Japanese ones in the
Japanese catalog. A grade's price is PokemonPriceTracker's recent weighted
price (odd sales filtered out, over the last 7 to 90 days depending on how
often the card sells), or the median of its sales when there's none.

Variants: one TCGPlayer product can cover several printings (a Holo and a
Reverse Holo). A printing's sales are used when PokemonPriceTracker lists
them separately; a card whose printing isn't split out of a product with
several gets no price here, rather than one from a mix of printings.
"""

from typing import Any

import httpx

from ..config import settings
from . import graded_sales


BASE_URL = "https://www.pokemonpricetracker.com/api/v2"
CREDITS_PER_CARD = 2
# Credits a refresh leaves unused, so a few lookups stay possible.
DAILY_RESERVE = 4

# The day's remaining credits, from the last response (None until one).
_remaining: int | None = None


class PriceTrackerError(Exception):
    pass


class OutOfCredits(PriceTrackerError):
    pass


def configured() -> bool:
    return bool(settings.pokemonpricetracker_api_key)


def _printing(name: str | None) -> str:
    """"Reverse_Holofoil" (PokeTrace) and "Reverse Holofoil" (here) alike."""
    return (name or "").replace("_", " ").strip().lower()


def sales_by_grade(data: dict[str, Any], variant: str | None) -> dict[str, Any] | None:
    """The card's sales by grade for its own printing; None when they can't
    be told apart from another printing's (see the module docstring)."""
    ebay = data.get("ebay") or {}

    for name, part in (ebay.get("salesByPrinting") or {}).items():
        if variant and _printing(name) == _printing(variant):
            return (part or {}).get("salesByGrade") or {}

    # Every printing's sales together, which is only this card's when the
    # product has one printing.
    printings = data.get("printingsAvailable") or list(data.get("variants") or {})
    if len(printings) <= 1:
        return ebay.get("salesByGrade") or {}
    return None


def price_for(sales: dict[str, Any], grade: str) -> dict[str, Any] | None:
    """One grade's price ("PSA_10"), as {"value", "sales", "used",
    "last_sale", "confidence", "method"}; None without sales."""
    found = sales.get(grade.lower().replace("_", "")) or {}
    count = found.get("count")
    if not count:
        return None

    smart = found.get("smartMarketPrice") or {}
    weighted = smart.get("price")
    has_weighted = isinstance(weighted, (int, float)) and weighted > 0
    value = weighted if has_weighted else found.get("medianPrice")
    if not isinstance(value, (int, float)) or value <= 0:
        return None

    return {
        "value": round(float(value), 2),
        "sales": int(count),
        "used": int(count),
        "last_sale": str(found.get("lastSaleDate") or "")[:10] or None,
        "confidence": smart.get("confidence") if has_weighted else None,
        "method": smart.get("method") if has_weighted else "median",
    }


async def _graded_prices(
    client: httpx.AsyncClient, card: dict[str, Any], reserve: int = DAILY_RESERVE
) -> dict[str, dict[str, Any]] | None:
    """Each PSA grade's price for `card` ({"PSA_10": price_for(...)}); None
    when PokemonPriceTracker doesn't have the card or its printing. Raises
    OutOfCredits rather than leave fewer than `reserve` credits today."""
    global _remaining

    tcgplayer_id = card.get("tcgplayer_id")
    if not tcgplayer_id:
        return None
    if _remaining is not None and _remaining < CREDITS_PER_CARD + reserve:
        raise OutOfCredits("PokemonPriceTracker's credits for today are used up.")

    params = {"tcgPlayerId": tcgplayer_id, "includeEbay": "true"}
    if graded_sales.is_japanese(card):
        params["language"] = "japanese"

    try:
        response = await client.get("/cards", params=params)
    except httpx.HTTPError as exc:
        raise PriceTrackerError(f"Couldn't reach PokemonPriceTracker: {exc}") from exc

    remaining = response.headers.get("x-ratelimit-daily-remaining")
    if remaining and remaining.isdigit():
        _remaining = int(remaining)

    if response.status_code in (401, 403):
        raise PriceTrackerError("PokemonPriceTracker rejected the key (check POKEMONPRICETRACKER_API_KEY).")
    if response.status_code == 429:
        raise OutOfCredits("PokemonPriceTracker's credits for today are used up.")
    if response.status_code >= 400:
        raise PriceTrackerError(f"PokemonPriceTracker returned HTTP {response.status_code}.")

    data = response.json().get("data")
    if isinstance(data, list):
        data = data[0] if data else None
    if not data or str(data.get("tcgPlayerId")) != str(tcgplayer_id):
        return None

    sales = sales_by_grade(data, card.get("variant"))
    if sales is None:
        return None

    prices = {grade: price_for(sales, grade) for grade in graded_sales.GRADES}
    return {grade: price for grade, price in prices.items() if price}


async def look_up(
    cards: list[dict[str, Any]], reserve: int = DAILY_RESERVE
) -> tuple[dict[str, dict[str, Any] | None], str | None]:
    """Each card's PSA prices by card id (None for a card it has no prices
    for), until only `reserve` of the day's credits would be left or a
    request fails. Returns them and why it stopped early, if it did."""
    if not configured():
        return {}, "POKEMONPRICETRACKER_API_KEY isn't set."

    results: dict[str, dict[str, Any] | None] = {}
    async with httpx.AsyncClient(
        base_url=BASE_URL,
        timeout=30,
        headers={"Authorization": f"Bearer {settings.pokemonpricetracker_api_key}"},
    ) as client:
        for card in cards:
            try:
                results[card["id"]] = await _graded_prices(client, card, reserve)
            except PriceTrackerError as exc:
                return results, str(exc)

    return results, None


def remaining() -> int | None:
    """Today's remaining credits, as last reported."""
    return _remaining
