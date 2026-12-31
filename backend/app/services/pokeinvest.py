"""PSA 9 / PSA 10 prices from PokeInvest (https://www.pokeinvest.io), for
raw cards in Grading Opportunities that the other sources have no price for,
and for the grading checker.

Free key: 500 calls a month (POST https://www.pokeinvest.io/data-api/free
with your email, or the form on the site), set as POKEINVEST_API_KEY. Each
price is the median of completed sales at that grade (eBay, TCGplayer,
auction houses) with the sale count and the window it covers. PokeInvest
asks for "Prices by PokeInvest" wherever its data appears.

Cards are looked up by TCGPlayer product. Where a regular and a reverse
holo printing share one, the regular printing answers, so Reverse Holo and
1st Edition cards are never looked up here.
"""

import asyncio
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from ..config import settings
from . import graded_sales, state_store


BASE_URL = "https://www.pokeinvest.io/api"
SITE_URL = "https://www.pokeinvest.io"
MONTHLY_CALLS = 500
# Lookups stop here, leaving a few calls for the grading checker.
STOP_AT = 450
USAGE_KEY = "pokeinvest_usage"
GRADES = {"PSA_9": "9", "PSA_10": "10"}
MIN_SPACING_SECONDS = 1.0

_last_request_at = 0.0
_lock = asyncio.Lock()


class PokeInvestError(Exception):
    pass


class OutOfCalls(PokeInvestError):
    pass


def configured() -> bool:
    return bool(settings.pokeinvest_api_key)


def _month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def usage() -> dict[str, Any]:
    """This month's calls ({"month", "calls", "limit"})."""
    saved = state_store.get(USAGE_KEY) or {}
    calls = saved.get("calls", 0) if saved.get("month") == _month() else 0
    return {"month": _month(), "calls": calls, "limit": MONTHLY_CALLS}


def calls_left() -> int:
    return max(0, STOP_AT - usage()["calls"])


def _count_call() -> None:
    current = usage()
    state_store.set(USAGE_KEY, {"month": current["month"], "calls": current["calls"] + 1})


def can_look_up(card: dict[str, Any]) -> bool:
    variant = card.get("variant") or ""
    return bool(card.get("tcgplayer_id")) and variant != "Reverse_Holofoil" and not variant.startswith("1st_Edition")


def prices_from(data: dict[str, Any]) -> dict[str, Any]:
    """{"PSA_9": {"value", "sales", "used", "window_days", "last_sale"},
    ..., "page_url"} - a grade only when it has graded_sales.MIN_SALES
    sales or more."""
    result: dict[str, Any] = {"page_url": data.get("page_url")}
    for entry in data.get("graded") or []:
        if (entry.get("grader") or "").upper() != "PSA":
            continue
        grade = next((key for key, value in GRADES.items() if str(entry.get("grade")) == value), None)
        sales = int(entry.get("sales") or 0)
        value = entry.get("median_usd")
        if grade is None or not isinstance(value, (int, float)) or value <= 0 or sales < graded_sales.MIN_SALES:
            continue
        result[grade] = {
            "value": round(float(value), 2),
            "sales": sales,
            "used": sales,
            "window_days": entry.get("window_days"),
            "last_sale": (entry.get("newest_sale") or {}).get("date"),
        }
    return result


async def look_up(card: dict[str, Any]) -> dict[str, Any]:
    """The card's PSA 9 / PSA 10 prices (prices_from), one call. Raises
    OutOfCalls when this month's calls are used up."""
    global _last_request_at

    if calls_left() <= 0:
        raise OutOfCalls(f"This month's PokeInvest calls are used up ({STOP_AT} of {MONTHLY_CALLS}).")

    async with _lock:
        wait = MIN_SPACING_SECONDS - (time.monotonic() - _last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.get(
                    f"{BASE_URL}/prices/{card['tcgplayer_id']}",
                    headers={"X-API-Key": settings.pokeinvest_api_key},
                )
        except httpx.HTTPError as exc:
            raise PokeInvestError(f"Couldn't reach PokeInvest: {exc}") from exc
        finally:
            _last_request_at = time.monotonic()

    _count_call()
    if response.status_code == 429:
        raise OutOfCalls("PokeInvest's calls for this month are used up.")
    if response.status_code in (401, 403):
        raise PokeInvestError("PokeInvest rejected the key (check POKEINVEST_API_KEY).")
    if response.status_code == 404:
        return {}
    if response.status_code >= 400:
        raise PokeInvestError(f"PokeInvest returned HTTP {response.status_code}.")
    return prices_from(response.json())
