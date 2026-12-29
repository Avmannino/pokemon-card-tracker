import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import cache, db, sports_api
from .config import settings
from .schemas import (
    AddCollectionRequest,
    GradedValuesRequest,
    GradingCheckRequest,
    PriceChartingLinkRequest,
    QuantityRequest,
    VariantChangeRequest,
)
from .services import (
    cardsight,
    graded_sales,
    grading,
    poketrace,
    price_sync,
    pricecharting,
    sports,
)
from .services.portfolio import build_dashboard, lot_price, value_changes
from .services.valuation import (
    build_market_values,
    is_manual_entry,
    variant_label,
    variant_options,
)


logger = logging.getLogger("main")


def _warm_cache() -> None:
    try:
        cache.get()
    except Exception:
        logger.exception("Building the collection at startup failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Built as soon as the backend starts, so the first visit doesn't wait.
    threading.Thread(target=_warm_cache, daemon=True).start()
    yield


app = FastAPI(
    title="Pokemon Card Tracker API",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# The dashboard returns a chart series per range; compress it.
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def clear_cache_after_changes(request: Request, call_next):
    """Any write (adding, removing, editing cards or prices) makes the cached
    collection and dashboard out of date - sports cards included, since
    their total is part of both - here and in every open page (see
    cache.changed). Checking sports prices changes nothing.

    Reads are never kept by the browser, so every device gets the current
    data."""
    response = await call_next(request)
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path != "/api/sports/prices":
        await run_in_threadpool(cache.changed)
    elif request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(sports_api.router)


@app.exception_handler(db.SportsTablesMissing)
async def sports_tables_missing(request: Request, exc: db.SportsTablesMissing) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(cardsight.CardSightUnavailable)
async def cardsight_unavailable(request: Request, exc: cardsight.CardSightUnavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(cardsight.CardSightError)
async def cardsight_failed(request: Request, exc: cardsight.CardSightError) -> JSONResponse:
    return JSONResponse(status_code=502, content={"detail": str(exc)})


def _variant_info(item: dict[str, Any], card: dict[str, Any]) -> dict[str, Any]:
    options = variant_options(card)
    distinct = {option.get("variant") for option in options}
    confirmed_at = item.get("variant_confirmed_at")

    return {
        "variant": card.get("variant"),
        "label": variant_label(card.get("variant")),
        # Other variants PokeTrace has for this exact printing (filled in by
        # the price sync); empty until known.
        "options": [
            {**option, "label": variant_label(option.get("variant"))}
            for option in options
        ],
        "confirmed_at": confirmed_at,
        "needs_confirmation": len(distinct) > 1 and not confirmed_at,
        "tracking_enabled": "variant_confirmed_at" in item,
    }


def serialize_collection_item(
    item: dict[str, Any],
    card: dict[str, Any],
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """`history`: the card's prices, oldest first; fetched when not given."""
    if history is None:
        history = list(reversed(db.get_price_snapshots(card["id"])))

    market_values = build_market_values(list(reversed(history)), card)

    owned_grade = item["ownership_grade"]
    owned_estimate = market_values.get(owned_grade, {}).get("estimate")
    quantity = int(item.get("quantity") or 1)

    return {
        **item,
        "card": card,
        "market_values": market_values,
        "owned_market_value_each": owned_estimate,
        # The price movement of the grade you own (raw or PSA) over a day, a
        # week and a month - never another grade's movement standing in.
        "owned_grade_changes": value_changes(
            history, owned_grade, card=card, added_at=item.get("created_at")
        ),
        "variant_info": _variant_info(item, card),
        "owned_market_value_total": (
            round(owned_estimate * quantity, 2)
            if owned_estimate is not None
            else None
        ),
    }


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# Each search is a PokeTrace request, and search-as-you-type repeats queries
# (backspacing, searching again), so results are reused for an hour.
SEARCH_CACHE_SECONDS = 3600
SEARCH_CACHE_SIZE = 500
_search_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}


@app.get("/api/search")
async def search(
    q: str = Query(min_length=2, max_length=100),
) -> dict[str, Any]:
    key = " ".join(q.lower().split())
    cached = _search_cache.get(key)
    if cached and time.monotonic() - cached[0] < SEARCH_CACHE_SECONDS:
        return {"results": cached[1]}

    try:
        cards = await poketrace.search_cards(q.strip())
    except poketrace.PokeTraceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if len(_search_cache) >= SEARCH_CACHE_SIZE:
        _search_cache.pop(min(_search_cache, key=lambda k: _search_cache[k][0]))
    _search_cache[key] = (time.monotonic(), cards)

    return {"results": cards}


def _load_collection_data() -> dict[str, Any]:
    """Everything the collection and dashboard are built from, read once
    for both. Reads that don't depend on each other run side by side."""
    sports_totals = db.reads.submit(_load_sports_totals)
    populations = db.reads.submit(price_sync.populations)
    last_syncs = db.reads.submit(price_sync.last_finished_syncs)
    items = db.get_collection_items()

    events_recorded = True
    try:
        events = db.get_collection_events()
    except Exception:
        # Table not created yet: current cards still chart from when each was
        # added, but nothing removed can be accounted for.
        logger.warning(
            "collection_events unavailable; run supabase/schema.sql",
            exc_info=True,
        )
        events = []
        events_recorded = False

    card_ids = {item["card_id"] for item in items} | {
        event["card_id"] for event in events
    }

    cards = db.reads.submit(db.get_cards, card_ids)

    return {
        "items": items,
        "events": events,
        "events_recorded": events_recorded,
        "snapshots": db.get_price_snapshots_for_cards(card_ids),
        "cards": cards.result(),
        "last_syncs": last_syncs.result(),
        "populations": populations.result(),
        **sports_totals.result(),
    }


def _load_sports_totals() -> dict[str, Any]:
    """The sports collection's current total and its totals over time, for
    the overall value, chart and performance numbers. Empty until the sports
    tables exist."""
    try:
        sports_items = db.get_sports_items()
        sports_cards = db.get_sports_cards({item["sports_card_id"] for item in sports_items})
    except Exception:
        logger.warning("Sports cards unavailable; leaving them out of the totals", exc_info=True)
        return {"sports_total": 0.0, "sports_card_count": 0, "sports_history": []}

    total = sports.collection_total(sports_items, sports_cards)
    try:
        history = db.get_sports_value_history()
    except Exception:
        logger.warning(
            "sports_value_history unavailable; run "
            "supabase/migrations/2026-11-29_sports_value_history.sql",
            exc_info=True,
        )
        history = []

    return {
        "sports_total": total,
        "sports_card_count": sum(int(item.get("quantity") or 1) for item in sports_items),
        "sports_history": sports.history_rows(history, total, datetime.now(timezone.utc)),
    }


def _build_collection(data: dict[str, Any]) -> dict[str, Any]:
    serialized = []

    for item in data["items"]:
        card = data["cards"].get(item["card_id"])
        if card:
            serialized.append(
                serialize_collection_item(item, card, data["snapshots"].get(card["id"], []))
            )

    known_totals = [
        float(item["owned_market_value_total"])
        for item in serialized
        if item["owned_market_value_total"] is not None
    ]

    pokemon_total = round(sum(known_totals), 2)
    sports_total = data.get("sports_total", 0.0)

    return {
        "items": serialized,
        "summary": {
            "item_count": len(serialized),
            # Pokemon only; includes the small hits, which are part of your
            # collection.
            "known_market_total": pokemon_total,
            "pokemon_total": pokemon_total,
            "sports_total": sports_total,
            "sports_card_count": data.get("sports_card_count", 0),
            # Pokemon and sports together.
            "combined_total": round(pokemon_total + sports_total, 2),
            "small_hits_count": sum(1 for item in serialized if item.get("small_hit")),
            "small_hits_total": round(
                sum(
                    float(item["owned_market_value_total"])
                    for item in serialized
                    if item.get("small_hit") and item["owned_market_value_total"] is not None
                ),
                2,
            ),
            "items_missing_owned_value": sum(
                1
                for item in serialized
                if item["owned_market_value_total"] is None
            ),
        },
    }


def _build_responses() -> dict[str, Any]:
    """The collection and dashboard as ready-to-send JSON, and the stored
    prices Grading Opportunities works from (see cache.py)."""
    data = _load_collection_data()
    dashboard = build_dashboard(
        items=data["items"],
        events=data["events"],
        cards=data["cards"],
        snapshots_by_card=data["snapshots"],
        events_recorded=data["events_recorded"],
        last_syncs=data["last_syncs"],
        sports_history=data.get("sports_history"),
    )

    collection = _build_collection(data)

    return {
        "collection": _json_bytes(collection),
        "dashboard": _json_bytes(dashboard),
        "grading_inputs": grading.inputs_from_collection(
            collection["items"], data["snapshots"], data.get("populations")
        ),
    }


def _json_bytes(value: Any) -> bytes:
    # As FastAPI's own JSON responses: compact, UTF-8, never NaN.
    return json.dumps(
        value,
        default=jsonable_encoder,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


cache.register(_build_responses)


@app.get("/api/collection")
def list_collection() -> Response:
    """Reads saved data only - never calls a pricing API."""
    return Response(cache.get()["collection"], media_type="application/json")


@app.get("/api/portfolio/dashboard")
def portfolio_dashboard() -> Response:
    """Includes each range's attribution (market movement vs cards added and
    removed) and biggest contributors."""
    return Response(cache.get()["dashboard"], media_type="application/json")


@app.get("/api/grading-opportunities")
def grading_opportunities(
    grading_cost: float | None = Query(default=None, ge=0, le=1000),
) -> dict[str, Any]:
    """Raw cards you own, ranked by grading upside. Reads stored prices
    only - opening the screen never calls a pricing API."""
    cost = settings.grading_cost if grading_cost is None else grading_cost
    result = grading.report(cache.get()["grading_inputs"], cost, settings.grading_cost)
    result["last_refresh"] = price_sync.get_status().get("grading_data")
    return result


def _record_add_event(
    item: dict[str, Any],
    card: dict[str, Any] | None = None,
    snapshots: list[dict[str, Any]] | None = None,
) -> None:
    """Book the card's entry into the collection at its market value right
    now (its card and prices are read when not given). If this fails (e.g. the table doesn't exist yet), the schema.sql
    backfill or the dashboard fall back to the row's creation time."""
    try:
        price = lot_price(
            db.get_price_snapshots(item["card_id"]) if snapshots is None else snapshots,
            item["ownership_grade"],
            added_at=item["created_at"],
            moment=item["created_at"],
            card=card or db.get_card(item["card_id"]),
        )
        db.insert_collection_event(
            collection_item_id=item["id"],
            card_id=item["card_id"],
            grade=item["ownership_grade"],
            event_type="ADD",
            quantity=int(item["quantity"]),
            occurred_at=item["created_at"],
            market_value_per_card=price,
        )
    except Exception:
        logger.exception(
            "Couldn't record ADD event for collection item %s", item["id"]
        )


@app.post("/api/collection")
async def add_to_collection(
    request: AddCollectionRequest,
) -> dict[str, Any]:
    card = db.save_card(request.card.model_dump())
    item = db.add_collection_item(
        card_id=card["id"],
        quantity=request.quantity,
        ownership_grade=request.ownership_grade,
        purchase_price=request.purchase_price,
        notes=request.notes,
        small_hit=request.small_hit,
    )

    if request.variant_siblings:
        options = [option.model_dump() for option in request.variant_siblings]
        if not any(o["poketrace_id"] == card["poketrace_id"] for o in options):
            options.append(
                {
                    "poketrace_id": card["poketrace_id"],
                    "variant": card.get("variant"),
                    "image_url": card.get("image_url"),
                    "rarity": card.get("rarity"),
                }
            )
        db.update_card_variant_siblings(
            card["id"],
            {
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "source": "search",
                "variants": sorted(options, key=lambda o: (o.get("variant") or "", o["poketrace_id"])),
            },
        )

    if request.variant_confirmed and db.set_item_variant_confirmed(item["id"]):
        item = {**item, "variant_confirmed_at": db.utc_now_iso()}

    # One PokeTrace call for the card you just added, so it shows a price
    # straight away instead of waiting for the next scheduled pull. This is
    # a deliberate single add, not a collection-wide refresh. If pricing is
    # unavailable, keep the card rather than losing the user's entry.
    price_error = None
    try:
        await price_sync.pull_card_raw_prices(card["id"])
    except Exception as exc:
        price_error = str(exc)
        logging.getLogger("main").exception(
            "Price fetch failed for newly added card %s", card["id"]
        )

    card = db.get_card(card["id"])
    snapshots = db.get_price_snapshots(card["id"])

    # Recorded after the price fetch, so the entry is valued at the price
    # you'd see for it right now.
    _record_add_event(item, card, snapshots)

    # The card goes where its value puts it, whichever page added it: under
    # $2 each into Small Hits, $2 or more into the main collection. With no
    # price yet (e.g. a graded card before you enter PSA values), it stays
    # where you added it.
    value_each = (
        build_market_values(snapshots, card)
        .get(item["ownership_grade"], {})
        .get("estimate")
    )
    to_small, to_main = price_sync.small_hit_moves([item], lambda _: value_each)
    if to_small or to_main:
        try:
            price_sync.apply_small_hit_moves(to_small, to_main)
            item = {**item, "small_hit": bool(to_small)}
        except Exception:
            logger.exception("Placing new card %s by value failed", item["id"])

    return {
        "item": serialize_collection_item(item, card, list(reversed(snapshots))),
        "price_error": price_error,
    }


@app.patch("/api/collection/{item_id}")
def set_collection_quantity(item_id: str, request: QuantityRequest) -> dict[str, Any]:
    """Changes how many copies of this card you hold. Extra copies are booked
    as cards added (an INCREASE at today's market value) and fewer as cards
    removed (a REMOVE), exactly like adding or removing them, so the chart
    never counts a quantity change as a gain or a loss."""
    item = db.get_collection_item(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Card not found in your collection.")

    held = int(item["quantity"])
    target = request.quantity
    if target == held:
        return {"quantity": held}

    if target < held:
        event = _book_removal_or_refuse(item, held - target)
    else:
        _ensure_add_event(item)
        now = datetime.now(timezone.utc)
        price = lot_price(
            db.get_price_snapshots(item["card_id"]),
            item["ownership_grade"],
            added_at=item["created_at"],
            moment=now,
            card=db.get_card(item["card_id"]),
        )
        try:
            event = db.insert_collection_event(
                collection_item_id=item["id"],
                card_id=item["card_id"],
                grade=item["ownership_grade"],
                event_type="INCREASE",
                quantity=target - held,
                occurred_at=now.isoformat(),
                market_value_per_card=price,
            )
        except Exception as exc:
            if "event_type" in str(exc) or "23514" in str(exc):
                raise HTTPException(
                    status_code=503,
                    detail=(
                        "Run supabase/migrations/2026-11-17_quantity_increases.sql "
                        "in Supabase first, then try again."
                    ),
                ) from exc
            raise

    try:
        db.update_collection_item_quantity(item_id, target)
    except Exception:
        # Keep the history consistent with what's actually in the collection.
        db.delete_collection_event(event["id"])
        raise

    return {"quantity": target, "market_value_per_card": event.get("market_value_per_card")}


@app.delete("/api/collection/{item_id}")
def remove_from_collection(
    item_id: str,
    quantity: int | None = Query(default=None, ge=1),
) -> dict[str, Any]:
    """Removes `quantity` copies (default: all) and books the removal at the
    cards' market value right now, so the performance chart treats it as a
    withdrawal instead of a loss and keeps the gains they had while owned."""
    item = db.get_collection_item(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Card not found in your collection.")

    event = _book_removal_or_refuse(item, quantity)

    held = int(item["quantity"])
    count = held if quantity is None else quantity

    try:
        if count == held:
            db.delete_collection_item(item_id)
        else:
            db.update_collection_item_quantity(item_id, held - count)
    except Exception:
        # Keep the history consistent with what's actually in the collection.
        db.delete_collection_event(event["id"])
        raise

    return {
        "removed": count,
        "remaining": held - count,
        "market_value_per_card": event.get("market_value_per_card"),
    }


def _ensure_add_event(item: dict[str, Any]) -> None:
    """Raises 503 if collection history isn't set up; records the ADD for a
    row that predates event tracking."""
    try:
        events = db.get_collection_events(item["id"])
    except Exception as exc:
        # Removing without recording it would erase this card's history, so
        # refuse rather than lose it.
        raise HTTPException(
            status_code=503,
            detail=(
                "Removal history isn't set up yet. Run the collection_events "
                "SQL in supabase/schema.sql, then try again."
            ),
        ) from exc

    if not any(event["event_type"] == "ADD" for event in events):
        # Added before event tracking and not backfilled yet: record when it
        # was added first, so the removal has a lot to come out of.
        removed_before = sum(int(event["quantity"]) for event in events)
        db.insert_collection_event(
            collection_item_id=item["id"],
            card_id=item["card_id"],
            grade=item["ownership_grade"],
            event_type="ADD",
            quantity=int(item["quantity"]) + removed_before,
            occurred_at=item["created_at"],
            market_value_per_card=None,
            recorded_by="backfill",
        )


def _book_removal_or_refuse(item: dict[str, Any], quantity: int | None) -> dict[str, Any]:
    """Records a REMOVE of `quantity` copies (default all) at the market
    value right now. Returns the event."""
    held = int(item["quantity"])
    count = held if quantity is None else quantity
    if count > held:
        raise HTTPException(
            status_code=400,
            detail=f"You only have {held} of this card.",
        )

    _ensure_add_event(item)

    now = datetime.now(timezone.utc)
    price = lot_price(
        db.get_price_snapshots(item["card_id"]),
        item["ownership_grade"],
        added_at=item["created_at"],
        moment=now,
        card=db.get_card(item["card_id"]),
    )

    return db.insert_collection_event(
        collection_item_id=item["id"],
        card_id=item["card_id"],
        grade=item["ownership_grade"],
        event_type="REMOVE",
        quantity=count,
        occurred_at=now.isoformat(),
        market_value_per_card=price,
    )


@app.post("/api/collection/{item_id}/variant")
async def set_collection_variant(
    item_id: str,
    request: VariantChangeRequest,
) -> dict[str, Any]:
    """Confirms or corrects which variant of a printing you own.

    Same variant: just marks it confirmed. Different variant: books the
    correction like a trade - the wrong variant leaves the collection at its
    market value and the right one joins at its own - so the performance
    chart shows no gain or loss from the correction, and each card's price
    history stays one variant. Old snapshots are left untouched on the old
    card; prices you entered by hand for graded grades come along, since they
    describe the card you actually own. Costs one PokeTrace request."""
    item = db.get_collection_item(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Card not found in your collection.")

    card = db.get_card(item["card_id"])
    if not card:
        raise HTTPException(status_code=404, detail="Card not found.")

    if request.poketrace_id == card["poketrace_id"]:
        if not db.set_item_variant_confirmed(item_id):
            raise HTTPException(
                status_code=503,
                detail=(
                    "Variant confirmation isn't set up yet. Run "
                    "supabase/migrations/2026-10-10_variant_identity.sql, then try again."
                ),
            )
        return {"changed": False, "item": serialize_collection_item(db.get_collection_item(item_id), card)}

    _ensure_add_event(item)

    try:
        remote = await poketrace.get_card(request.poketrace_id)
    except poketrace.PokeTraceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if (
        str(remote.get("id")) != request.poketrace_id
        or poketrace.printing_key(remote) != poketrace.saved_printing_key(card)
    ):
        raise HTTPException(
            status_code=400,
            detail="That's not a variant of the same card (set and number must match).",
        )

    new_card = db.save_card(poketrace.normalize_card(remote))
    price_sync.store_raw_prices(new_card, remote)

    if card.get("variant_siblings"):
        db.update_card_variant_siblings(new_card["id"], card["variant_siblings"])

    # Carry your manual graded prices over (newest per grade), marked with
    # where they came from. Automated prices stay with the variant they
    # were recorded for.
    carried = {}
    for snapshot in db.get_price_snapshots(card["id"]):
        if snapshot["grade"] != "RAW" and is_manual_entry(snapshot):
            carried.setdefault((snapshot["grade"], snapshot["source"]), snapshot)

    for snapshot in carried.values():
        db.insert_price_snapshot(
            card_id=new_card["id"],
            grade=snapshot["grade"],
            source=snapshot["source"],
            value=float(snapshot["value"]),
            source_url=snapshot.get("source_url"),
            observed_at=snapshot["observed_at"],
            metadata={
                **(snapshot.get("metadata") or {}),
                "carried_from_card_id": card["id"],
                "carried_from_snapshot_id": snapshot.get("id"),
            },
        )

    new_item = db.add_collection_item(
        card_id=new_card["id"],
        quantity=int(item["quantity"]),
        ownership_grade=item["ownership_grade"],
        purchase_price=item.get("purchase_price"),
        notes=item.get("notes"),
        small_hit=bool(item.get("small_hit")),
    )
    _record_add_event(new_item)

    try:
        remove_event = _book_removal_or_refuse(item, None)
        try:
            db.delete_collection_item(item_id)
        except Exception:
            db.delete_collection_event(remove_event["id"])
            raise
    except Exception:
        # Undo the new row so you don't end up holding both variants.
        db.delete_collection_item(new_item["id"])
        for event in db.get_collection_events(new_item["id"]):
            db.delete_collection_event(event["id"])
        raise

    db.set_item_variant_confirmed(new_item["id"])

    # Same physical slab, so its cert number (and so its photo) comes along.
    if item.get("psa_cert_number"):
        try:
            db.set_item_cert(new_item["id"], item["psa_cert_number"])
        except Exception:
            logging.getLogger("main").exception("Couldn't carry the slab over")

    return {
        "changed": True,
        "item": serialize_collection_item(
            db.get_collection_item(new_item["id"]) or new_item,
            db.get_card(new_card["id"]),
        ),
    }


@app.get("/api/refresh-status")
def refresh_status() -> dict[str, Any]:
    """Sync progress and results, and the data version: open pages poll
    this and reload when the version moves (a change from another device,
    or a scheduled sync)."""
    return {**price_sync.get_status(), "data_version": cache.version()}


@app.post("/api/refresh-now", status_code=202)
async def refresh_now() -> dict[str, bool]:
    """Manual "Refresh Prices": starts a real sync (raw + graded) in the
    background; progress is reported by /api/refresh-status."""
    try:
        price_sync.start_manual_sync()
    except price_sync.SyncBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except price_sync.SyncCooldown as exc:
        minutes = -(-exc.retry_after // 60)
        raise HTTPException(
            status_code=429,
            detail=(
                "Prices were synced recently. You can sync again in "
                f"{minutes} min."
            ),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc

    return {"started": True}


@app.post("/api/refresh-graded", status_code=202)
async def refresh_graded() -> dict[str, bool]:
    """"Refresh Graded Cards": updates your PSA prices from recent sales in
    the background. Never runs on a schedule;
    progress is reported by /api/refresh-status."""
    try:
        price_sync.start_graded_refresh()
    except price_sync.SyncBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {"started": True}


@app.post("/api/grading-checker/card")
async def grading_checker_card(
    request: GradingCheckRequest,
    grading_cost: float | None = Query(default=None, ge=0, le=1000),
) -> dict[str, Any]:
    """Grading checker: any card's grading outlook, without adding it - its
    raw price from the card search, its PSA 9 / PSA 10 prices from recent
    sales (one or two Card API searches) and its PSA population (one
    PokeTrace request, skipped when few are left today)."""
    card = {**request.model_dump(), "id": request.poketrace_id}
    found, stopped = await graded_sales.look_up([card])
    if stopped:
        raise HTTPException(status_code=503, detail=f"Recent sales unavailable: {stopped}")

    population, population_note = None, None
    try:
        population = await poketrace.get_population(request.poketrace_id)
    except poketrace.PokeTraceError as exc:
        population_note = f"No PSA population report today: {exc}"

    cost = settings.grading_cost if grading_cost is None else grading_cost
    return {
        **grading.check_card(card, request.raw_value, found.get(card["id"]), population, cost),
        "population_note": population_note,
    }


@app.get("/api/cards/{card_id}/recent-graded-prices")
async def recent_graded_prices(card_id: str) -> dict[str, Any]:
    """A card's PSA 8 / 9 / 10 prices from its recent sales, to fill in the
    PSA values form (one or two Card API searches; nothing is saved)."""
    card = db.get_card(card_id)
    if not card:
        raise HTTPException(status_code=404, detail="Card not found.")

    found, stopped = await graded_sales.look_up([card])
    if stopped:
        raise HTTPException(status_code=503, detail=f"Recent sales unavailable: {stopped}")

    summary = found.get(card_id)
    if summary is None:
        raise HTTPException(status_code=400, detail="This card has no number to search its sales by.")

    grades = ("PSA_8", "PSA_9", "PSA_10")
    return {
        "source": price_sync.GRADED_SALES_SOURCE,
        "prices": {
            grade: {key: value for key, value in price.items() if key != "recent"} if price else None
            for grade in grades
            for price in [graded_sales.priced(summary, grade)]
        },
        "notes": {
            grade: graded_sales.describe(summary, grade)
            for grade in grades
            if graded_sales.priced(summary, grade) is None
        },
    }


@app.put("/api/cards/{card_id}/pricecharting-link")
async def set_pricecharting_link(
    card_id: str,
    request: PriceChartingLinkRequest,
) -> dict[str, Any]:
    """Links a raw card to its PriceCharting page for Grading Opportunities
    (or removes the link). Saving a link reads that one page right away, so
    the card's PSA 9 / PSA 10 prices show without waiting for the next
    refresh."""
    card = db.get_card(card_id)
    if not card:
        raise HTTPException(status_code=404, detail="Card not found.")

    url = None
    if request.url and request.url.strip():
        url = pricecharting.page_url(request.url)
        if url is None:
            raise HTTPException(
                status_code=400,
                detail="That isn't a PriceCharting card page (it should look like "
                "https://www.pricecharting.com/game/...).",
            )

    db.set_pricecharting_link(card_id, url)

    price_error = None
    if url:
        try:
            if not await price_sync.pull_card_grading_prices(card_id, url):
                price_error = "PriceCharting has no Grade 9 or PSA 10 price on that page."
        except Exception as exc:
            price_error = str(exc)
            logger.exception("Reading the PriceCharting page for card %s failed", card_id)

    return {"url": url, "price_error": price_error}


@app.post("/api/refresh-grading-data", status_code=202)
async def refresh_grading_data() -> dict[str, bool]:
    """Refreshes Grading Opportunities' PSA 9 / PSA 10 prices (a batch from
    PokemonPriceTracker, and The Card API's recent sales every few days)
    and PSA populations (PokeTrace) for the raw cards (Small Hits left out),
    in the background. Run daily by .github/workflows/grading-data.yml;
    progress is reported by /api/refresh-status."""
    try:
        price_sync.start_grading_refresh()
    except price_sync.SyncBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {"started": True}


@app.post("/api/refresh-small-hits", status_code=202)
async def refresh_small_hits() -> dict[str, bool]:
    """"SYNC SMALL HITS": prices the cards in the Small Hits drawer in the
    background. Nothing else ever syncs them; progress is reported by
    /api/refresh-status."""
    try:
        price_sync.start_small_hits_sync()
    except price_sync.SyncBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {"started": True}


@app.post("/api/cards/{card_id}/graded-values")
async def save_graded_values(
    card_id: str,
    request: GradedValuesRequest,
) -> dict[str, Any]:
    """Saves your PSA values for a card: the ones you typed, or - with a
    PriceCharting link and no values (or read_from_page) - the PSA 8, 9 and
    10 prices read from that page now (one request). Either way they're
    your prices, and Refresh Graded Cards keeps the grade you own updated
    from the link."""
    card = db.get_card(card_id)
    if not card:
        raise HTTPException(status_code=404, detail="Card not found.")

    typed = {
        grade: value
        for grade, value in {
            "PSA_7": request.psa_7,
            "PSA_8": request.psa_8,
            "PSA_9": request.psa_9,
            "PSA_10": request.psa_10,
        }.items()
        if value is not None
    }
    page = pricecharting.page_url(request.source_url)
    read_page = request.read_from_page or (not typed and page is not None)

    if read_page:
        if page is None:
            raise HTTPException(
                status_code=400,
                detail="Paste a PriceCharting card page to read the prices from it.",
            )
        try:
            prices = await pricecharting.get_prices(page)
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=f"Couldn't read the PriceCharting page: {exc}"
            ) from exc

        values = {grade: price for grade, price in prices.items() if price is not None}
        if not values:
            raise HTTPException(
                status_code=400,
                detail="PriceCharting has no Grade 8, Grade 9 or PSA 10 price on that page.",
            )
    else:
        values = typed

    if not values:
        raise HTTPException(
            status_code=400,
            detail="Enter at least one PSA value, or paste a PriceCharting card link to read them.",
        )

    saved = [
        db.insert_price_snapshot(
            card_id=card_id,
            grade=grade,
            source=request.source,
            value=value,
            source_url=request.source_url,
            metadata={
                "entry_method": "manual",
                **(
                    {
                        "read_from": "PriceCharting",
                        "price_label": pricecharting.GRADE_LABELS[grade],
                        "page_url": page,
                    }
                    if read_page
                    else {}
                ),
            },
        )
        for grade, value in values.items()
    ]

    snapshots = db.get_price_snapshots(card_id)
    market_values = build_market_values(snapshots)

    # A new PSA price can take the card across $2 either way.
    try:
        price_sync.apply_small_hit_moves(
            *price_sync.small_hit_moves(
                [item for item in db.get_collection_items() if item["card_id"] == card_id],
                lambda item: market_values.get(item["ownership_grade"], {}).get("estimate"),
            )
        )
    except Exception:
        logger.exception("Moving card %s between Small Hits and the collection failed", card_id)

    return {
        "saved": len(saved),
        "read_from_page": read_page,
        "values": values,
        "market_values": market_values,
    }
