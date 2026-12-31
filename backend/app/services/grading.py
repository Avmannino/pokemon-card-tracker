"""Grading opportunities: raw cards you own whose PSA 9 / PSA 10 prices are
well above their raw price.

A market-opportunity tool only - it can't know what grade a card would get.
Everything comes from prices already stored (the collection's own
valuation), so opening the screen never calls a pricing API.

Variant safety: a card's raw, PSA 9 and PSA 10 values all come from that
card's own price history, and each card row is exactly one printing and
variant (see poketrace.match_exact). Graded data that can't be tied to the
variant (TCGGO on a product shared by several variants) is already left out
by valuation.evaluate, so such a card shows as unavailable rather than with
another variant's prices.
"""

from typing import Any

from .pricecharting import page_url


# Default cost of grading one card (fees, shipping, insurance). The page can
# override it per request; GRADING_COST in the backend environment changes
# the default (see config.py).
DEFAULT_GRADING_COST = 30.0

# The opportunity score (0-100) is three plain parts:
#
#   PSA 10 upside   up to 60 points: 60 x (PSA 10 net upside / $150),
#                   capped at 60, where net upside = PSA 10 - raw - grading,
#                   then scaled by the gem rate (below).
#   PSA 9 safety    up to 30 points: 30 x (PSA 9 / (raw + grading)), capped
#                   at 30 - how much of what you put in a PSA 9 gives back.
#                   0 when the PSA 9 price is unknown.
#   Price data      up to 10 points: 10 x (sales behind the graded prices / 5),
#                   capped at 10; 5 when the count isn't known (e.g. a price
#                   you entered).
#
# Gem rate: the share of PSA-graded copies that got a PSA 10, from PSA's
# population report (via PokeTrace). A PSA 10's upside only
# counts as often as cards actually get one, so the upside part is scaled by
# gem rate / 50%, capped at 1: a card that gems half the time or more keeps
# full credit, one that almost never gems keeps almost none. Unscaled when
# there's no report yet, or fewer than MIN_GRADED copies to judge from.
UPSIDE_POINTS = 60
UPSIDE_FULL_AT = 150.0
SAFETY_POINTS = 30
DATA_POINTS = 10
DATA_FULL_AT_SALES = 5
GEM_RATE_FULL_AT = 0.5
MIN_GRADED = 20

# Expected value: what grading is worth on average, from PSA's population
# report - the chance of a 10 times the PSA 10 price, plus the chance of a 9
# times the PSA 9 price, plus the rest (an 8 or lower) at the raw price,
# minus the raw price and grading. The copies people send in are usually
# their best, so a 10 is counted at this share of the reported gem rate
# (the rest goes to 8 or lower).
GEM_RATE_DISCOUNT = 0.8
# High Risk however good the odds when a PSA 9 gives back less than this
# share of the raw price plus grading.
MIN_PSA9_RETURN = 0.5
# ... or when grading is expected to net less than this share of the
# grading cost ($6 at $30): about break-even isn't worth the risk.
MIN_EXPECTED_SHARE = 0.2

SCORE_EXPLANATION = (
    "Score out of 100: up to 60 for PSA 10 net upside (full at +$150 after "
    "grading), scaled by the card's gem rate - the share of PSA-graded "
    "copies that got a 10, from PSA's population report - "
    "with full credit at 50% or more; up to 30 for how much of the raw value "
    "plus grading cost a PSA 9 gives back; and up to 10 for how many sales "
    "the graded prices come from. Expected: what grading nets on average - "
    "each grade's chance from PSA's population report (a 10 counted at 80% "
    "of the gem rate, since people send in their best copies; an 8 or lower "
    "at the raw price) times its price, minus the raw price and grading. "
    "Labels: Not Worth Grading when even a PSA 10 doesn't cover the raw value "
    "plus grading; High Risk when grading is expected to lose money or about "
    "break even (net less than a fifth of the grading cost), or a PSA 9 would "
    "give back less than half of the raw price plus grading; Not "
    "Enough Data when there's no population report and no PSA 9 price; "
    "otherwise Excellent (75+), Strong (55+) or Moderate. Without a "
    "population report a card is High Risk when a PSA 9 would lose money. "
    "Market opportunity only - actual grade depends on card condition."
)


def expected_outcome(
    raw: float, psa9: float | None, psa10: float, population: list[int] | None, grading_cost: float
) -> dict[str, Any] | None:
    """Grading's expected net (see GEM_RATE_DISCOUNT) and the chances it's
    worked out from; None without a population report of MIN_GRADED copies.
    An unknown PSA 9 price counts as the raw price."""
    graded = sum(population) if population else 0
    if graded < MIN_GRADED:
        return None

    ten = population[9] / graded * GEM_RATE_DISCOUNT
    nine = population[8] / graded
    lower = max(0.0, 1 - ten - nine)
    expected = ten * psa10 + nine * (psa9 if psa9 is not None else raw) + lower * raw
    return {
        "net": round(expected - raw - grading_cost, 2),
        "psa10_chance": round(ten * 100, 1),
        "psa9_chance": round(nine * 100, 1),
    }


# Small hits (under $2 each) are left out - grading a common never pays -
# except these rarities, whose PSA 10s can sell for far more than the raw
# card. Exact names, so "Rare" alone never counts.
CHASE_RARITIES = {
    "illustration rare", "special illustration rare", "ultra rare", "hyper rare",
    "mega hyper rare", "secret rare", "art rare", "special art rare", "super rare",
    "character rare", "character super rare", "shiny rare", "shiny super rare",
    "shiny ultra rare", "rainbow rare", "gold rare", "amazing rare",
    "rare secret", "rare ultra", "rare rainbow", "rare shiny",
}


def worth_checking(item: dict[str, Any], card: dict[str, Any] | None) -> bool:
    """A raw card Grading Opportunities looks at: any in the main collection,
    and small hits of a chase rarity (CHASE_RARITIES)."""
    if item.get("ownership_grade") != "RAW":
        return False
    if not item.get("small_hit"):
        return True
    return ((card or {}).get("rarity") or "").strip().lower() in CHASE_RARITIES


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _grade_value(values: dict[str, Any] | None) -> dict[str, Any]:
    """The parts of a grade's valuation (valuation.build_market_values) the
    analysis uses."""
    values = values or {}
    sales = [
        component.get("sale_count")
        for component in values.get("components") or []
        if component.get("role") in ("primary", "supporting")
        and component.get("sale_count") is not None
    ]
    return {
        "value": values.get("estimate"),
        "method": values.get("method"),
        "summary": values.get("summary"),
        "as_of": values.get("last_updated"),
        "sales": max(sales) if sales else None,
    }


def _language(card: dict[str, Any]) -> str:
    return "Japanese" if "(Japanese)" in (card.get("name") or "") else "English"


def _population(rows: list[dict[str, Any]], link: str | None) -> list[int] | None:
    """The newest PSA population saved from the card's linked PriceCharting
    page (price_sync._grading_snapshot_rows). One read from a page it's no
    longer linked to is another card's, so it's ignored."""
    url = page_url(link)
    if url is None:
        return None

    for row in reversed(rows):
        meta = row.get("metadata") or {}
        if meta.get("psa_population") and page_url(meta.get("page_url")) == url:
            return meta["psa_population"]

    return None


def _pct(rate: float) -> str:
    return f"{rate:.1%}" if rate < 0.1 else f"{rate:.0%}"


def inputs_from_collection(
    items: list[dict[str, Any]],
    snapshots_by_card: dict[str, list[dict[str, Any]]] | None = None,
    populations: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """One entry per raw card you own, from the serialized collection (main.
    serialize_collection_item). Several rows of the same card are one entry
    with their quantities added up. `populations` (price_sync.populations,
    from PokeTrace) supplies the PSA population; failing that, one saved from
    the card's PriceCharting page (`snapshots_by_card`, each card's price
    history, oldest first)."""
    snapshots_by_card = snapshots_by_card or {}
    populations = populations or {}
    by_card: dict[str, dict[str, Any]] = {}

    for item in items:
        card = item["card"]
        if not worth_checking(item, card):
            continue

        quantity = int(item.get("quantity") or 1)
        if card["id"] in by_card:
            by_card[card["id"]]["quantity"] += quantity
            continue

        values = item.get("market_values") or {}
        link = (card.get("marketplace_urls") or {}).get("pricecharting_url")
        by_card[card["id"]] = {
            "collection_item_id": item["id"],
            "card": {
                key: card.get(key)
                for key in ("id", "name", "card_number", "set_name", "variant", "rarity", "image_url")
            },
            "language": _language(card),
            "pricecharting_url": link,
            "quantity": quantity,
            "small_hit": bool(item.get("small_hit")),
            "raw": _grade_value(values.get("RAW")),
            "psa9": _grade_value(values.get("PSA_9")),
            "psa10": _grade_value(values.get("PSA_10")),
            "psa_population": (populations.get(card["id"]) or {}).get("counts")
            or _population(snapshots_by_card.get(card["id"], []), link),
        }

    return list(by_card.values())


def evaluate(entry: dict[str, Any], grading_cost: float) -> dict[str, Any]:
    """One raw card's grading outlook at `grading_cost` per card."""
    raw = entry["raw"]["value"]
    psa9 = entry["psa9"]["value"]
    psa10 = entry["psa10"]["value"]

    population = entry.get("psa_population")
    graded = sum(population) if population else 0
    gem_rate = population[9] / graded if graded >= MIN_GRADED else None

    result: dict[str, Any] = {
        "collection_item_id": entry["collection_item_id"],
        "card": entry["card"],
        "language": entry["language"],
        "pricecharting_url": entry.get("pricecharting_url"),
        "quantity": entry["quantity"],
        "small_hit": entry["small_hit"],
        "raw_value": raw,
        "psa9_value": psa9,
        "psa10_value": psa10,
        "grading_cost": round(grading_cost, 2),
        "graded_as_of": entry["psa10"]["as_of"],
        "graded_source": entry["psa10"]["summary"],
        "psa9_source": entry["psa9"]["summary"],
        # Percent of PSA-graded copies that got a 10, out of psa_graded.
        "gem_rate": round(gem_rate * 100, 1) if gem_rate is not None else None,
        "psa_graded": graded or None,
        "psa10_population": population[9] if population else None,
        "available": False,
        "unavailable_reason": None,
        "psa10_premium": None,
        "psa10_premium_pct": None,
        "psa10_multiple": None,
        "psa10_net": None,
        "psa9_premium": None,
        "psa9_multiple": None,
        "psa9_net": None,
        "score": None,
        "label": None,
        "risk_note": None,
        "expected_net": None,
        "psa10_chance": None,
        "psa9_chance": None,
        "credits": sorted({
            "PokeInvest" for part in ("psa9", "psa10") if entry[part].get("method") == "pokeinvest"
        }),
        "score_parts": [],
    }

    if raw is None:
        result["unavailable_reason"] = "No raw price yet."
        return result
    if raw <= 0:
        result["unavailable_reason"] = "Raw price is $0, so premiums can't be measured."
        return result
    if psa10 is None:
        why = entry["psa10"].get("summary") or "No recent PSA 10 sales found yet."
        result["unavailable_reason"] = f"Graded pricing unavailable. {why}" + (
            # Your own raw cards are looked up in turn (price_sync._pull_tracker_batch).
            " PSA prices are looked up daily, about 20 cards at a time."
            if entry.get("collection_item_id")
            else ""
        )
        return result

    psa10_net = psa10 - raw - grading_cost
    psa9_net = psa9 - raw - grading_cost if psa9 is not None else None

    gem_factor = _clamp(gem_rate / GEM_RATE_FULL_AT) if gem_rate is not None else 1.0
    upside = UPSIDE_POINTS * _clamp(psa10_net / UPSIDE_FULL_AT) * gem_factor
    if gem_rate is not None:
        gem_detail = f" {_pct(gem_rate)} of PSA-graded copies got a 10, so it counts {gem_factor:.0%}."
    elif graded:
        gem_detail = f" Only {graded} graded by PSA, too few for a gem rate, so it counts in full."
    else:
        gem_detail = " No PSA population yet, so it counts in full."

    safety = (
        SAFETY_POINTS * _clamp(psa9 / (raw + grading_cost))
        if psa9 is not None and raw + grading_cost > 0
        else 0.0
    )
    sales_counts = [
        count
        for count in (entry["psa10"]["sales"], entry["psa9"]["sales"] if psa9 is not None else None)
        if count is not None
    ]
    sales = min(sales_counts) if sales_counts else None
    data = (
        DATA_POINTS * _clamp(sales / DATA_FULL_AT_SALES)
        if sales is not None
        else DATA_POINTS / 2
    )
    score = round(upside + safety + data)

    by_score = (
        "Excellent Opportunity" if score >= 75
        else "Strong Opportunity" if score >= 55
        else "Moderate Opportunity"
    )
    outcome = expected_outcome(raw, psa9, psa10, population, grading_cost)
    psa9_return = psa9 / (raw + grading_cost) if psa9 is not None else None

    if psa10_net <= 0:
        label = "Not Worth Grading"
        risk_note = "Even a PSA 10 wouldn't cover the raw value plus grading."
    elif outcome is not None:
        odds = (
            f"{outcome['psa10_chance']:.0f}% chance of a 10 and {outcome['psa9_chance']:.0f}% of a 9"
        )
        expected = f"{'+' if outcome['net'] >= 0 else '-'}${abs(outcome['net']):,.2f}"
        if outcome["net"] < 0:
            label = "High Risk"
            risk_note = f"Expected to lose money: with a {odds}, grading nets {expected} on average."
        elif outcome["net"] < grading_cost * MIN_EXPECTED_SHARE:
            label = "High Risk"
            risk_note = f"Expected to about break even: with a {odds}, grading nets {expected} on average."
        elif psa9_return is not None and psa9_return < MIN_PSA9_RETURN:
            label = "High Risk"
            risk_note = (
                f"A PSA 9 would give back only {psa9_return:.0%} of the raw price plus grading, "
                f"though with a {odds} grading nets {expected} on average."
            )
        else:
            label = by_score
            if psa9_net is None:
                downside = "PSA 9 price unknown (counted at the raw price)"
            elif psa9_net < 0:
                downside = f"A PSA 9 would lose ${-psa9_net:,.2f}"
            else:
                downside = "A PSA 9 still covers the raw value and grading cost"
            risk_note = f"{downside}; with a {odds}, grading nets {expected} on average."
    elif psa9_net is None:
        label = "Not Enough Data"
        risk_note = "No PSA population report or PSA 9 price yet, so the downside can't be checked."
    elif psa9_net < 0:
        label = "High Risk"
        risk_note = (
            f"A PSA 9 would lose ${-psa9_net:,.2f} after grading, and without a population "
            "report the chance of a 10 is unknown."
        )
    else:
        label = by_score
        risk_note = "A PSA 9 still covers the raw value and grading cost."

    result.update(
        {
            "available": True,
            "psa10_premium": round(psa10 - raw, 2),
            "psa10_premium_pct": round((psa10 - raw) / raw * 100, 1),
            "psa10_multiple": round(psa10 / raw, 2),
            "psa10_net": round(psa10_net, 2),
            "psa9_premium": round(psa9 - raw, 2) if psa9 is not None else None,
            "psa9_multiple": round(psa9 / raw, 2) if psa9 is not None else None,
            "psa9_net": round(psa9_net, 2) if psa9_net is not None else None,
            "score": score,
            "label": label,
            "risk_note": risk_note,
            "expected_net": outcome["net"] if outcome else None,
            "psa10_chance": outcome["psa10_chance"] if outcome else None,
            "psa9_chance": outcome["psa9_chance"] if outcome else None,
            "score_parts": [
                {
                    "name": "PSA 10 upside",
                    "points": round(upside, 1),
                    "max": UPSIDE_POINTS,
                    "detail": (
                        f"Nets {'+' if psa10_net >= 0 else '-'}${abs(psa10_net):,.2f} after grading."
                        + gem_detail
                    ),
                },
                {
                    "name": "PSA 9 safety",
                    "points": round(safety, 1),
                    "max": SAFETY_POINTS,
                    "detail": (
                        f"A PSA 9 gives back {psa9 / (raw + grading_cost):.0%} of raw + grading."
                        if psa9 is not None
                        else "PSA 9 price unknown."
                    ),
                },
                {
                    "name": "Price data",
                    "points": round(data, 1),
                    "max": DATA_POINTS,
                    "detail": (
                        f"Graded prices from {sales} sale{'s' if sales != 1 else ''}."
                        if sales is not None
                        else "Sale count unknown (a price you entered)."
                    ),
                },
            ],
        }
    )
    return result


def check_card(
    card: dict[str, Any],
    raw_value: float | None,
    sales: dict[str, Any] | None,
    population: dict[str, Any] | None,
    grading_cost: float,
    fallback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The grading outlook of any card, owned or not: its raw price (from the
    card search), its PSA 9 / PSA 10 prices from recent sales
    (graded_sales.summarize) and its PSA population (poketrace.
    population_from). Scored and labeled exactly like your own raw cards."""
    from . import graded_sales

    def grade(key):
        price = graded_sales.priced(sales, key)
        if price is None and (fallback or {}).get(key):
            # PokeInvest (pokeinvest.prices_from), for a grade with too few
            # recent sales here.
            found = fallback[key]
            return {
                "value": found["value"],
                "method": "pokeinvest",
                "summary": f"Median of {found['sales']} sales (Prices by PokeInvest).",
                "as_of": found.get("last_sale"),
                "sales": found["sales"],
            }
        return {
            "value": price["value"] if price else None,
            "method": "recent_sales",
            "summary": "Median of recent PSA sales." if price else graded_sales.describe(sales, key),
            "as_of": price["last_sale"] if price else None,
            "sales": price["sales"] if price else None,
        }

    entry = {
        "collection_item_id": None,
        "card": {
            key: card.get(key)
            for key in ("id", "name", "card_number", "set_name", "variant", "rarity", "image_url")
        },
        "language": _language(card),
        "pricecharting_url": None,
        "quantity": 0,
        "small_hit": False,
        "raw": {"value": raw_value, "method": "poketrace", "summary": "Raw market price.",
                "as_of": None, "sales": None},
        "psa9": grade("PSA_9"),
        "psa10": grade("PSA_10"),
        "psa_population": (population or {}).get("counts"),
    }
    return evaluate(entry, grading_cost)


def report(
    inputs: list[dict[str, Any]],
    grading_cost: float,
    default_grading_cost: float = DEFAULT_GRADING_COST,
) -> dict[str, Any]:
    """Every raw card's outlook, the most interesting first: available ones
    by score (then PSA 10 net upside), then the ones without graded prices."""
    rows = [evaluate(entry, grading_cost) for entry in inputs]
    rows.sort(
        key=lambda row: (
            not row["available"],
            -(row["score"] or 0),
            -(row["psa10_net"] or 0),
            -(row["raw_value"] or 0),
        )
    )

    return {
        "grading_cost": round(grading_cost, 2),
        "default_grading_cost": round(default_grading_cost, 2),
        "raw_cards": len(rows),
        "available": sum(1 for row in rows if row["available"]),
        "linked": sum(1 for row in rows if row["pricecharting_url"]),
        "score_explanation": SCORE_EXPLANATION,
        "opportunities": rows,
    }
