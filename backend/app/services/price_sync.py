import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .. import cache, db
from ..config import settings
from . import graded_sales, grading, pokeinvest, pokemonpricetracker, poketrace, state_store
from .valuation import (
    build_market_values,
    is_auto_refreshed,
    is_manual_entry,
    latest_by_source,
)


logger = logging.getLogger("price_sync")

# Cards are looked up 20 per PokeTrace request, so 300 cards is about 15
# requests a sync - two syncs a day stay far under PokeTrace Free's 250.
MAX_CARDS_PER_PULL = 300

# A sync stops once PokeTrace's remaining daily requests reach this, leaving
# the rest for searches and adding cards.
RAW_SYNC_RESERVE = 20

# Cards worth less than this each, in the grade you own, belong in Small
# Hits; at or above it, in the main collection. Every sync re-sorts them.
SMALL_HIT_LIMIT = 2.0

# Refresh Prices runs a real sync, so repeated clicks are spaced out to keep
# PokeTrace's 250 a day for the scheduled syncs (the GitHub Action runs the
# same sync).
MANUAL_SYNC_COOLDOWN = timedelta(minutes=15)

# One sync at a time; `_progress` is what the status endpoint reports while
# it runs.
_sync_lock = asyncio.Lock()
_progress: dict[str, Any] = {
    "running": False,
    "kind": None,
    "phase": None,
    "done": 0,
    "total": 0,
}
_background_tasks: set[asyncio.Task] = set()


class SyncBusy(RuntimeError):
    pass


class SyncCooldown(RuntimeError):
    def __init__(self, retry_after: int) -> None:
        super().__init__(f"Sync is on cooldown for {retry_after}s.")
        self.retry_after = retry_after


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.refresh_timezone)


def _now() -> datetime:
    return datetime.now(_tz())


def _slots_around(now: datetime) -> list[datetime]:
    slots = set()

    for offset in (-1, 0, 1):
        day = now.date() + timedelta(days=offset)
        for clock in (settings.refresh_am_time, settings.refresh_pm_time):
            slots.add(datetime.combine(day, clock, tzinfo=_tz()))

    return sorted(slots)


def next_slot(now: datetime) -> datetime:
    """The next scheduled sync (the GitHub Action's AM and PM times)."""
    return min(slot for slot in _slots_around(now) if slot > now)


def _read_state() -> dict[str, Any] | None:
    return state_store.get("price_sync")


def _write_state(state: dict[str, Any]) -> None:
    state_store.set("price_sync", state)


def _raw_snapshot_rows(card: dict[str, Any], remote: dict[str, Any]) -> list[dict[str, Any]]:
    """The Near Mint snapshots to save for `card` from `remote` (already
    matched exactly), as insert_price_snapshot arguments."""
    return [
        {
            "card_id": card["id"],
            "grade": "RAW",
            "source": raw_source["source"],
            "value": raw_source["value"],
            "source_url": raw_source.get("source_url"),
            "observed_at": raw_source.get("observed_at"),
            "metadata": raw_source.get("metadata"),
        }
        for raw_source in poketrace.extract_raw_sources(remote)
    ]


def store_raw_prices(card: dict[str, Any], remote: dict[str, Any]) -> int:
    """Saves Near Mint snapshots from `remote`, which must already be matched
    to `card` exactly (match_exact), and refreshes the catalog details."""
    # One write, so the card's sources share a saved time.
    rows = _raw_snapshot_rows(card, remote)
    db.insert_price_snapshots(rows)

    # Update mutable catalog information too.
    normalized = poketrace.normalize_card(remote)
    normalized["poketrace_id"] = card["poketrace_id"]
    db.save_card(normalized)

    return len(rows)


async def pull_card_raw_prices(card_id: str) -> int:
    """One card's raw prices (used when a card is added or its variant is
    changed): a single exact lookup by its PokeTrace id."""
    card = db.get_card(card_id)
    if not card:
        raise LookupError(f"Card {card_id} not found.")

    remote, problem = poketrace.match_exact(
        card, [await poketrace.get_card(card["poketrace_id"])]
    )
    if remote is None:
        raise poketrace.PokeTraceError(problem)

    return store_raw_prices(card, remote)


def _new_raw_record() -> dict[str, Any]:
    return {
        "attempted": 0,
        "succeeded": 0,
        "failed": 0,
        "skipped": 0,
        "stopped_early": None,
        "requests": 0,
        "issues": [],
    }


def _new_pricecharting_record() -> dict[str, Any]:
    # Refresh Graded Cards' results (state "pricecharting", named for where
    # its prices first came from).
    return {
        "attempted": 0,
        # Priced from recent sales; of those, how many came out at a new
        # price and how many at the one they already had.
        "updated": 0,
        "changed": 0,
        "unchanged": 0,
        # Priced by PokemonPriceTracker (the rest by The Card API), and why
        # it stopped being asked partway, if it did.
        "from_tracker": 0,
        "tracker_stopped": None,
        "no_price": 0,
        "failed": 0,
        "skipped": 0,
        "blended": 0,
        "requests": 0,
        "stopped_early": None,
        "issues": [],
    }


def _card_ids_for_pull(limit: int, small_hits: bool = False) -> tuple[list[str], int]:
    """(unique card ids to pull, how many were left out by `limit`). A card
    held in several collection rows is pulled once.

    Small hits (cards in the Small Hits drawer) are only pulled by the
    small-hits sync (`small_hits=True`), and that sync pulls nothing else. A
    card you also hold outside Small Hits is priced by the regular syncs."""
    items = db.get_collection_items()
    regular = {item["card_id"] for item in items if not item.get("small_hit")}

    if small_hits:
        card_ids = [
            item["card_id"]
            for item in items
            if item.get("small_hit") and item["card_id"] not in regular
        ]
    else:
        card_ids = [item["card_id"] for item in items if not item.get("small_hit")]

    unique_card_ids = list(dict.fromkeys(card_ids))
    return unique_card_ids[:limit], max(0, len(unique_card_ids) - limit)


@asynccontextmanager
async def _syncing(kind: str):
    async with _sync_lock:
        _progress.update(running=True, kind=kind, phase="raw", done=0, total=0)

        try:
            yield
        finally:
            _progress.update(running=False, phase=None)


def _note(record: dict[str, Any], card: dict[str, Any], problem: str) -> None:
    record["issues"] = (record.get("issues") or [])[:24] + [
        {"card_id": card["id"], "name": card.get("name"), "problem": problem}
    ]


async def _pull_raw(
    record: dict[str, Any],
    small_hits: bool = False,
) -> None:
    """Pulls raw prices for every card in the collection, counting results
    into `record`.

    Cards are looked up 20 TCGPlayer products per request, which returns
    every variant of those printings; each card is then matched to its exact
    PokeTrace id and variant. A card missing from the batch is looked up on
    its own; a sibling variant is never used in its place."""
    card_ids, record["skipped"] = _card_ids_for_pull(MAX_CARDS_PER_PULL, small_hits)
    cards = db.get_cards(card_ids)
    ordered = [cards[card_id] for card_id in card_ids if card_id in cards]
    _progress.update(phase="raw", done=0, total=len(ordered))

    by_printing: dict[tuple[str, str, str] | None, list[dict[str, Any]]] = {}
    for card in ordered:
        by_printing.setdefault(poketrace.saved_printing_key(card), []).append(card)

    batched = [key for key in by_printing if key is not None]
    singles = by_printing.get(None, [])
    done = 0

    # Matched cards wait here and are saved a batch at a time (one request
    # for their prices, one for their catalog details) rather than a few
    # requests per card.
    pending_rows: list[dict[str, Any]] = []
    pending_cards: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]] = []

    def flush() -> None:
        rows, updates = list(pending_rows), list(pending_cards)
        pending_rows.clear()
        pending_cards.clear()
        if not updates:
            return

        try:
            db.insert_price_snapshots(rows)
        except Exception as exc:
            logger.exception("Saving synced prices failed")
            record["failed"] += len(updates)
            for card, _, _ in updates:
                _note(record, card, f"Saving failed: {exc}")
            return

        record["succeeded"] += len(updates)

        try:
            db.refresh_saved_cards(updates)
        except Exception:
            # Prices are saved; only names/images/variants missed a refresh.
            logger.exception("Refreshing card details failed")

    async def handle(card: dict[str, Any], remote_cards: list[dict[str, Any]]) -> None:
        nonlocal done
        record["attempted"] += 1

        try:
            remote, problem = poketrace.match_exact(card, remote_cards)

            if problem == "not_returned":
                record["requests"] += 1
                remote, problem = poketrace.match_exact(
                    card,
                    [await poketrace.get_card(card["poketrace_id"], reserve=RAW_SYNC_RESERVE)],
                )

            if remote is None:
                record["failed"] += 1
                _note(record, card, problem)
            else:
                siblings = poketrace.variant_siblings(
                    poketrace.saved_printing_key(card), remote_cards or [remote]
                )
                pending_rows.extend(_raw_snapshot_rows(card, remote))
                pending_cards.append((card, poketrace.normalize_card(remote), siblings))
        except poketrace.PokeTraceRateLimited:
            raise
        except Exception as exc:
            record["failed"] += 1
            _note(record, card, f"{type(exc).__name__}: {exc}")
            logger.exception("Price pull failed for card %s", card["id"])

        done += 1
        _progress["done"] = done

    try:
        for start in range(0, len(batched), poketrace.TCGPLAYER_IDS_PER_REQUEST):
            chunk = batched[start:start + poketrace.TCGPLAYER_IDS_PER_REQUEST]

            try:
                remote_cards = await poketrace.get_cards_by_tcgplayer_ids(
                    [key[0] for key in chunk], reserve=RAW_SYNC_RESERVE
                )
                record["requests"] += 1
            except poketrace.PokeTraceRateLimited:
                raise
            except Exception as exc:
                logger.exception("Batched price lookup failed")
                for key in chunk:
                    for card in by_printing[key]:
                        record["attempted"] += 1
                        record["failed"] += 1
                        _note(record, card, f"Lookup failed: {exc}")
                        done += 1
                        _progress["done"] = done
                continue

            for key in chunk:
                for card in by_printing[key]:
                    await handle(card, remote_cards)

            flush()

        for card in singles:
            await handle(card, [])
    except poketrace.PokeTraceRateLimited as exc:
        record["stopped_early"] = str(exc)
    finally:
        flush()


# Where Refresh Graded Cards saves a price for a grade that hasn't had one
# kept up to date before, by where it came from.
GRADED_SALES_SOURCE = "Recent eBay sales (The Card API)"
TRACKER_SOURCE = "Recent sales (PokemonPriceTracker)"


async def _pull_graded_sales(record: dict[str, Any]) -> None:
    """Updates the PSA price of the grade you own of each graded card from
    its recent PSA sales, counting results into `record`: PokemonPriceTracker
    first (pokemonpricetracker, when its key is set and it has credits left
    today), The Card API (graded_sales) for any grade it has no price for.

    A price you typed yourself is left alone; one a refresh set before (from
    PriceCharting, or recent sales) is replaced. The new value is saved under
    the same source name as the price it updates, so it replaces it rather
    than being blended with it. One lookup per card covers every grade."""
    items = [
        item
        for item in db.get_collection_items()
        if item["ownership_grade"] in graded_sales.GRADES and not item.get("small_hit")
    ]
    owned: dict[str, set[str]] = {}
    for item in items:
        owned.setdefault(item["card_id"], set()).add(item["ownership_grade"])

    cards = db.get_cards(list(owned))
    snapshots = db.get_price_snapshots_for_cards(list(owned))

    # card id -> [(grade, the kept-up-to-date rows it replaces)]
    targets: dict[str, list[tuple[str, list[dict[str, Any]]]]] = {}
    for card_id, grades in owned.items():
        latest = latest_by_source(list(reversed(snapshots.get(card_id, []))))
        for grade in sorted(grades):
            manual = [row for (row_grade, _), row in latest.items() if row_grade == grade and is_manual_entry(row)]
            newest = max(manual, key=lambda row: row.get("observed_at") or "", default=None)
            if newest is not None and not is_auto_refreshed(newest):
                record["skipped"] += 1
                continue
            rows = sorted((row for row in manual if is_auto_refreshed(row)), key=lambda row: row["source"])
            targets.setdefault(card_id, []).append((grade, rows))

    _progress.update(phase="graded_sales", done=0, total=len(targets))

    # Why each source stopped being asked (None while it's still in use).
    tracker_stopped = None if pokemonpricetracker.configured() else "not set up"
    card_api_stopped = None

    for index, (card_id, grades) in enumerate(targets.items()):
        card = cards.get(card_id) or {"id": card_id}
        record["attempted"] += len(grades)

        tracked: dict[str, Any] = {}
        if tracker_stopped is None:
            found, tracker_stopped = await pokemonpricetracker.look_up([card])
            tracked = found.get(card_id) or {}
            if tracker_stopped:
                record["tracker_stopped"] = f"{tracker_stopped} The Card API priced the rest."

        summary = None
        if card_api_stopped is None and any(grade not in tracked for grade, _ in grades):
            record["requests"] += 1
            found, card_api_stopped = await graded_sales.look_up([card])
            summary = found.get(card_id)
            if card_api_stopped:
                record["stopped_early"] = f"{card_api_stopped} PSA prices were left as they were."

        for grade, rows in grades:
            if grade in tracked:
                price = tracked[grade]
                updates = [(row, row["source"] if row else TRACKER_SOURCE, price) for row in rows or [None]]
            elif card_api_stopped:
                record["failed"] += 1
                continue
            elif summary is None:
                record["no_price"] += 1
                _note(record, card, "No card number to search its sales by.")
                continue
            else:
                # Enough sales: their median. Too few: the new ones averaged
                # into each current price (graded_sales.blend), never the same
                # sale twice - a price a refresh set records its newest sale.
                price = graded_sales.priced(summary, grade)
                updates = (
                    [(row, row["source"] if row else GRADED_SALES_SOURCE, price) for row in rows or [None]]
                    if price is not None
                    else [
                        (row, row["source"], graded_sales.blend(
                            float(row["value"]), (summary or {}).get(grade), (row.get("metadata") or {}).get("last_sale")
                        ))
                        for row in rows
                    ]
                )
                updates = [(row, source, update) for row, source, update in updates if update is not None]
                if not updates:
                    record["no_price"] += 1
                    _note(record, card, graded_sales.describe(summary, grade))
                    continue

            changed = False
            for row, source, update in updates:
                same_value = row is not None and round(float(row["value"]), 2) == round(update["value"], 2)
                # The same sales as last time: nothing to save.
                if same_value and (row.get("metadata") or {}).get("last_sale") == update["last_sale"]:
                    continue

                db.insert_price_snapshot(
                    card_id=card_id,
                    grade=grade,
                    source=source,
                    value=update["value"],
                    metadata=(
                        _tracker_metadata(grade, update)
                        if grade in tracked
                        else _recent_sales_metadata(grade, update, entry_method="recent_sales")
                    ),
                )
                changed = changed or not same_value

            record["updated"] += 1
            record["changed" if changed else "unchanged"] += 1
            if grade in tracked:
                record["from_tracker"] += 1
            elif price is None:
                record["blended"] += 1

        _progress["done"] = index + 1

        if tracker_stopped and card_api_stopped:
            break


def _recent_sales_metadata(grade: str, price: dict[str, Any], **extra: Any) -> dict[str, Any]:
    label = grade.replace("_", " ")
    used = price["used"]
    sales = f"{used} {'new ' if price.get('blended') else ''}{label} sale{'s' if used != 1 else ''}"
    return {
        **extra,
        "provider": "The Card API",
        "price_label": (
            f"the last price averaged with {sales}" if price.get("blended") else f"the last {sales}"
        ),
        **({"blended": True} if price.get("blended") else {}),
        "sale_count": price["sales"],
        "last_sale": price["last_sale"],
    }


def _tracker_metadata(grade: str, price: dict[str, Any]) -> dict[str, Any]:
    """For a PokemonPriceTracker price (pokemonpricetracker.price_for) of a
    grade you own: kept up to date like a price you entered."""
    return {"entry_method": "recent_sales", **_tracker_price_metadata(grade, price)}


def _tracker_price_metadata(grade: str, price: dict[str, Any]) -> dict[str, Any]:
    """For a PokemonPriceTracker price; on its own, a raw card's PSA price
    for Grading Opportunities (valuation's "tracker_guide")."""
    label = grade.replace("_", " ")
    sales = f"{price['sales']} {label} sale{'s' if price['sales'] != 1 else ''}"
    return {
        "provider": "PokemonPriceTracker",
        "price_label": (
            f"the recent price of {sales}, {price['confidence']} confidence"
            if price.get("confidence")
            else f"the median of {sales}"
        ),
        "sale_count": price["sales"],
        "last_sale": price["last_sale"],
        "confidence": price.get("confidence"),
        "price_method": price.get("method"),
    }


def small_hit_moves(items, value_each) -> tuple[list[str], list[str]]:
    """(item ids to move into Small Hits, item ids to move back to the
    collection), by each item's current value per card (`value_each`).
    Items without a value stay where they are."""
    to_small: list[str] = []
    to_main: list[str] = []

    for item in items:
        each = value_each(item)
        if each is None:
            continue
        if each < SMALL_HIT_LIMIT and not item.get("small_hit"):
            to_small.append(item["id"])
        elif each >= SMALL_HIT_LIMIT and item.get("small_hit"):
            to_main.append(item["id"])

    return to_small, to_main


def apply_small_hit_moves(to_small: list[str], to_main: list[str]) -> dict[str, int]:
    db.set_small_hit(to_small, True)
    db.set_small_hit(to_main, False)
    return {"to_small_hits": len(to_small), "to_collection": len(to_main)}


def reclassify_small_hits() -> dict[str, int]:
    """Puts every card on the side its current value belongs to: under $2
    each into Small Hits, $2 or more back into the main collection."""
    items = db.get_collection_items()
    card_ids = list({item["card_id"] for item in items})
    cards = db.get_cards(card_ids)
    snapshots = db.get_price_snapshots_for_cards(card_ids)
    values: dict[str, dict[str, Any]] = {}

    def value_each(item: dict[str, Any]) -> float | None:
        card = cards.get(item["card_id"])
        if card is None:
            return None
        if card["id"] not in values:
            values[card["id"]] = build_market_values(
                list(reversed(snapshots.get(card["id"], []))), card
            )
        return values[card["id"]].get(item["ownership_grade"], {}).get("estimate")

    return apply_small_hit_moves(*small_hit_moves(items, value_each))


async def _reclassify(record: dict[str, Any]) -> None:
    """After a sync: move cards that crossed $2 either way, noting how many
    in `record` for the sync's summary."""
    try:
        record["moved"] = await asyncio.to_thread(reclassify_small_hits)
    except Exception:
        logger.exception("Moving cards between Small Hits and the collection failed")


async def _rebuild_cache() -> None:
    """Rebuilds the collection and dashboard right away, so the page reload
    after a sync (and the first visit after a scheduled one) is instant."""
    _progress.update(phase="finishing")
    try:
        db.forget_old_price_history()
        await asyncio.to_thread(cache.rebuild)
    except Exception:
        logger.exception("Rebuilding the cached collection failed")


def _manual_cooldown_remaining() -> int:
    manual = (_read_state() or {}).get("manual")
    if not manual:
        return 0

    elapsed = _now() - datetime.fromisoformat(manual["started_at"])
    return max(0, int((MANUAL_SYNC_COOLDOWN - elapsed).total_seconds()) + 1)


def start_manual_sync() -> None:
    """Starts a full sync in the background (raw + graded). Raises SyncBusy
    if one is already running and SyncCooldown if the last manual sync was
    too recent."""
    if _progress["running"] or _sync_lock.locked():
        raise SyncBusy("A price sync is already running.")

    remaining = _manual_cooldown_remaining()
    if remaining > 0:
        raise SyncCooldown(remaining)

    # Claimed now, before the task gets to run, so a second click can't slip
    # in between.
    _progress.update(running=True, kind="manual", phase="raw", done=0, total=0)

    task = asyncio.create_task(_manual_sync())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _manual_sync() -> None:
    try:
        async with _syncing("manual"):
            record: dict[str, Any] = {
                "started_at": _now().isoformat(),
                "finished_at": None,
                "error": None,
                "raw": _new_raw_record(),
            }

            state = _read_state() or {}
            state["manual"] = record
            _write_state(state)

            try:
                await _pull_raw(record["raw"])
            except Exception as exc:
                logger.exception("Manual raw price sync failed")
                record["error"] = f"{type(exc).__name__}: {exc}"

            await _reclassify(record)

            record["finished_at"] = _now().isoformat()
            state = _read_state() or {}
            state["manual"] = record
            _write_state(state)

            await _rebuild_cache()

            logger.info(
                "Manual sync finished: raw %s/%s",
                record["raw"]["succeeded"],
                record["raw"]["attempted"],
            )
    finally:
        _progress.update(running=False, phase=None)


def start_graded_refresh() -> None:
    """Updates your graded cards' PSA prices from recent sales in the
    background. Only the Refresh Graded Cards button starts this; no
    scheduled or Refresh Prices sync does. Raises SyncBusy if any sync is
    already running."""
    if _progress["running"] or _sync_lock.locked():
        raise SyncBusy("A price sync is already running.")

    # Claimed now, before the task gets to run, so a second click can't slip
    # in between.
    _progress.update(
        running=True, kind="graded_refresh", phase="graded_sales", done=0, total=0
    )

    task = asyncio.create_task(_graded_refresh())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _graded_refresh() -> None:
    try:
        async with _syncing("graded_refresh"):
            record: dict[str, Any] = {
                "started_at": _now().isoformat(),
                "finished_at": None,
                "error": None,
                **_new_pricecharting_record(),
            }

            state = _read_state() or {}
            state["pricecharting"] = record
            _write_state(state)

            try:
                await _pull_graded_sales(record)
            except Exception as exc:
                logger.exception("Graded card refresh failed")
                record["error"] = f"{type(exc).__name__}: {exc}"

            await _reclassify(record)

            record["finished_at"] = _now().isoformat()
            state = _read_state() or {}
            state["pricecharting"] = record
            # The Last Syncs panel keeps listing this refresh's changes until
            # another one changes a price (see last_finished_syncs).
            if record["changed"]:
                state["graded_last_change"] = {
                    "started_at": record["started_at"],
                    "finished_at": record["finished_at"],
                }
            _write_state(state)

            await _rebuild_cache()

            logger.info(
                "Graded card refresh finished: %s of %s updated",
                record["updated"],
                record["attempted"],
            )
    finally:
        _progress.update(running=False, phase=None)


def last_finished_syncs() -> list[dict[str, Any]]:
    """The most recent finished sync of each kind, oldest first, each as
    {"kind", "started_at", "finished_at"}: "prices" for Refresh Prices
    (which the scheduled GitHub Action also runs), "graded" for Refresh
    Graded Cards and "small_hits" for SYNC SMALL HITS. Empty before the first; a sync still running isn't
    counted until it finishes.

    A Refresh Graded Cards that changed no price (recent sales rarely move
    within a day) doesn't replace the last one that did: that one is given
    instead, with "checked_at" saying when the newer one finished."""
    state = _read_state() or {}
    finished = [
        {
            "kind": kind,
            "started_at": record["started_at"],
            "finished_at": record["finished_at"],
        }
        for kind, record in (
            ("prices", state.get("manual")),
            ("graded", state.get("pricecharting")),
            ("small_hits", state.get("small_hits")),
        )
        if record and record.get("started_at") and record.get("finished_at")
    ]

    graded = state.get("pricecharting") or {}
    last_change = state.get("graded_last_change")
    if graded.get("finished_at") and graded.get("changed") == 0 and last_change:
        for sync in finished:
            if sync["kind"] == "graded" and (
                datetime.fromisoformat(last_change["finished_at"])
                < datetime.fromisoformat(sync["started_at"])
            ):
                sync.update(last_change, checked_at=graded["finished_at"])

    return sorted(finished, key=lambda sync: datetime.fromisoformat(sync["started_at"]))


# Grading Opportunities' prices from each raw card's recent PSA 9 / PSA 10
# sales on The Card API. (Older rows from PriceCharting, before it started
# refusing automated requests, are "PriceCharting price guide".)
GRADING_SALES_SOURCE = "Recent PSA sales (The Card API)"
GRADING_GRADES = ("PSA_9", "PSA_10")

# Grading Opportunities' PokemonPriceTracker prices: up to this many raw
# cards a run (the refresh runs daily), those looked up longest ago first,
# with only the credits Refresh Graded Cards won't need.
TRACKER_GUIDE_SOURCE = "PokemonPriceTracker recent sales"
TRACKER_BATCH_SIZE = 20
# Which raw cards it has looked up, and when The Card API last went
# through them: {"checked": {card id: {"at", "grades"}}, "card_api_at"}.
TRACKER_STATE_KEY = "grading_tracker"
# The Card API goes through the raw cards this often ...
CARD_API_EVERY = timedelta(days=3)
# ... skipping those PokemonPriceTracker priced (PSA 9 and PSA 10) this
# recently.
TRACKER_FRESH = timedelta(days=7)

# PokeInvest fills in raw cards still without a PSA 9 or PSA 10 price: up
# to this many a run (about 300 of its 500 free calls a month), each card at
# most once in POKEINVEST_FRESH. Kept in the TRACKER_STATE_KEY state as
# "pokeinvest": {card id: when}.
POKEINVEST_SOURCE = "PokeInvest price guide"
POKEINVEST_PER_RUN = 10
POKEINVEST_FRESH = timedelta(days=14)

# Each card's PSA population report from PokeTrace, kept in app_state:
# {card id: {"counts", "total", "gem_rate", "updated_at", "fetched_at"}}.
POPULATION_KEY = "psa_population"
# PSA's report changes slowly, and PokeTrace's population requests are few.
POPULATION_MAX_AGE = timedelta(days=7)


def _new_grading_record() -> dict[str, Any]:
    return {
        # PokemonPriceTracker: cards looked up, how many it priced, and why
        # it stopped partway, if it did.
        "tracker_checked": 0,
        "tracker_priced": 0,
        "tracker_stopped": None,
        # The Card API (when it ran this time).
        "card_api_ran": False,
        # PokeInvest: cards looked up for a missing PSA 9 / PSA 10, how many
        # it priced, and why it stopped, if it did.
        "pokeinvest_checked": 0,
        "pokeinvest_priced": 0,
        "pokeinvest_note": None,
        "attempted": 0,
        "updated": 0,
        "failed": 0,
        "no_sales": 0,
        "populations": 0,
        "population_note": None,
        "stopped_early": None,
        "issues": [],
    }


def grading_sales_rows(card_id: str, summary: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Snapshots of a raw card's PSA 9 / PSA 10 prices from recent sales."""
    rows = []
    for grade in GRADING_GRADES:
        price = graded_sales.priced(summary, grade)
        if price is not None:
            rows.append({
                "card_id": card_id,
                "grade": grade,
                "source": GRADING_SALES_SOURCE,
                "value": price["value"],
                "metadata": _recent_sales_metadata(grade, price),
            })
    return rows


async def _pull_grading_data(record: dict[str, Any]) -> None:
    """Grading Opportunities' prices for each raw card it looks at (grading.
    worth_checking: the main collection's, and small hits of a chase rarity),
    then its PSA population report (refresh_populations):

    - PokemonPriceTracker's PSA 9 and PSA 10, for up to TRACKER_BATCH_SIZE
      cards a run, those looked up longest ago first (_pull_tracker_batch);
    - every CARD_API_EVERY, recent PSA sales from The Card API, one search
      per card, for the cards PokemonPriceTracker hasn't priced lately."""
    items = db.get_collection_items()
    raw = [item for item in items if item["ownership_grade"] == "RAW"]
    graded_cards = len({
        item["card_id"] for item in items
        if item["ownership_grade"] != "RAW" and not item.get("small_hit")
    })
    cards = db.get_cards(list(dict.fromkeys(item["card_id"] for item in raw)))
    card_ids = list(dict.fromkeys(
        item["card_id"] for item in raw if grading.worth_checking(item, cards.get(item["card_id"]))
    ))
    ordered = [cards[card_id] for card_id in card_ids if card_id in cards]

    state = state_store.get(TRACKER_STATE_KEY) or {}
    rows: list[dict[str, Any]] = []

    try:
        await _pull_tracker_batch(ordered, graded_cards, state, rows, record)

        last = state.get("card_api_at")
        if not last or _now() - datetime.fromisoformat(last) >= CARD_API_EVERY:
            await _pull_card_api_grading(ordered, state, rows, record)

        await _pull_pokeinvest_gaps(ordered, state, rows, record)
    finally:
        # Saved together at the end (or wherever it stopped).
        db.insert_price_snapshots(rows)
        state_store.set(TRACKER_STATE_KEY, state)

    await refresh_populations(ordered, record)


async def _pull_tracker_batch(
    cards: list[dict[str, Any]],
    graded_cards: int,
    state: dict[str, Any],
    rows: list[dict[str, Any]],
    record: dict[str, Any],
) -> None:
    """PokemonPriceTracker's PSA 9 / PSA 10 for the raw cards looked up
    longest ago (never first), adding their snapshots to `rows`. It leaves
    the credits a Refresh Graded Cards of every graded card would use."""
    if not pokemonpricetracker.configured():
        return

    checked = state.setdefault("checked", {})
    due = sorted(
        (card for card in cards if card.get("tcgplayer_id")),
        key=lambda card: (checked.get(card["id"]) or {}).get("at") or "",
    )[:TRACKER_BATCH_SIZE]
    reserve = graded_cards * pokemonpricetracker.CREDITS_PER_CARD + pokemonpricetracker.DAILY_RESERVE

    _progress.update(phase="grading", done=0, total=len(due))
    for index, card in enumerate(due):
        found, stopped = await pokemonpricetracker.look_up([card], reserve=reserve)
        if stopped:
            record["tracker_stopped"] = stopped
            break

        prices = found.get(card["id"]) or {}
        priced = [grade for grade in GRADING_GRADES if grade in prices]
        rows.extend(
            {
                "card_id": card["id"],
                "grade": grade,
                "source": TRACKER_GUIDE_SOURCE,
                "value": prices[grade]["value"],
                "metadata": _tracker_price_metadata(grade, prices[grade]),
            }
            for grade in priced
        )
        checked[card["id"]] = {"at": _now().isoformat(), "grades": priced}
        record["tracker_checked"] += 1
        record["tracker_priced"] += bool(priced)
        _progress["done"] = index + 1


def pokeinvest_rows(card_id: str, prices: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for grade in GRADING_GRADES:
        price = prices.get(grade)
        if price is None:
            continue
        window = f" over {price['window_days']} days" if price.get("window_days") else ""
        rows.append({
            "card_id": card_id,
            "grade": grade,
            "source": POKEINVEST_SOURCE,
            "value": price["value"],
            "source_url": prices.get("page_url"),
            "metadata": {
                "provider": "PokeInvest",
                "price_label": f"{price['sales']} {grade.replace('_', ' ')} sales{window}",
                "sale_count": price["sales"],
                "window_days": price.get("window_days"),
                "last_sale": price.get("last_sale"),
                "page_url": prices.get("page_url"),
            },
        })
    return rows


async def _pull_pokeinvest_gaps(
    cards: list[dict[str, Any]],
    state: dict[str, Any],
    rows: list[dict[str, Any]],
    record: dict[str, Any],
) -> None:
    """PokeInvest's PSA 9 / PSA 10 for raw cards still without one of them
    after the other sources (stored prices and this run's `rows`), up to
    POKEINVEST_PER_RUN, those never or longest ago looked up first."""
    if not pokeinvest.configured():
        return

    now = _now()
    asked = state.setdefault("pokeinvest", {})
    history = db.get_price_snapshots_for_cards([card["id"] for card in cards])
    fresh = {}
    for row in rows:
        fresh.setdefault(row["card_id"], []).append({**row, "observed_at": now.isoformat()})

    def missing(card):
        newest_first = fresh.get(card["id"], []) + list(reversed(history.get(card["id"], [])))
        values = build_market_values(newest_first, card)
        return any(values.get(grade, {}).get("estimate") is None for grade in GRADING_GRADES)

    def recently_asked(card):
        at = asked.get(card["id"])
        return bool(at) and now - datetime.fromisoformat(at) < POKEINVEST_FRESH

    due = [
        card for card in cards
        if pokeinvest.can_look_up(card) and not recently_asked(card) and missing(card)
    ]
    due.sort(key=lambda card: asked.get(card["id"]) or "")

    for card in due[:POKEINVEST_PER_RUN]:
        try:
            prices = await pokeinvest.look_up(card)
        except pokeinvest.OutOfCalls as exc:
            record["pokeinvest_note"] = str(exc)
            return
        except pokeinvest.PokeInvestError as exc:
            record["pokeinvest_note"] = str(exc)
            return

        asked[card["id"]] = now.isoformat()
        record["pokeinvest_checked"] += 1
        found = pokeinvest_rows(card["id"], prices)
        rows.extend(found)
        record["pokeinvest_priced"] += bool(found)


async def _pull_card_api_grading(
    cards: list[dict[str, Any]],
    state: dict[str, Any],
    rows: list[dict[str, Any]],
    record: dict[str, Any],
) -> None:
    """Recent PSA sales from The Card API for the raw cards PokemonPriceTracker
    hasn't priced (PSA 9 and PSA 10) within TRACKER_FRESH, adding their
    snapshots to `rows`."""
    now = _now()
    checked = state.get("checked") or {}

    def recently_priced(card):
        seen = checked.get(card["id"]) or {}
        return (
            set(GRADING_GRADES) <= set(seen.get("grades") or [])
            and now - datetime.fromisoformat(seen["at"]) < TRACKER_FRESH
        )

    todo = [card for card in cards if not recently_priced(card)]
    record["card_api_ran"] = True
    _progress.update(phase="grading", done=0, total=len(todo))

    for index, card in enumerate(todo):
        record["attempted"] += 1
        found, stopped = await graded_sales.look_up([card])
        if stopped:
            record["failed"] += 1
            record["stopped_early"] = stopped
            return

        card_rows = grading_sales_rows(card["id"], found.get(card["id"]))
        rows.extend(card_rows)
        if card_rows:
            record["updated"] += 1
        else:
            record["no_sales"] += 1
        _progress["done"] = index + 1

    state["card_api_at"] = now.isoformat()


def populations() -> dict[str, dict[str, Any]]:
    try:
        return state_store.get(POPULATION_KEY) or {}
    except Exception:
        logger.exception("Reading PSA populations failed")
        return {}


async def refresh_populations(cards: list[dict[str, Any]], record: dict[str, Any]) -> None:
    """Each card's PSA population report from PokeTrace, oldest first, for
    those last read over a week ago, while PokeTrace's population requests
    last (the rest wait for the next run)."""
    saved = populations()
    now = _now()

    def fetched(card):
        at = (saved.get(card["id"]) or {}).get("fetched_at")
        return datetime.fromisoformat(at) if at else None

    due = [card for card in cards if card.get("poketrace_id") and not (
        fetched(card) and now - fetched(card) < POPULATION_MAX_AGE
    )]
    due.sort(key=lambda card: fetched(card) or datetime.min.replace(tzinfo=now.tzinfo))

    _progress.update(phase="population", done=0, total=len(due))
    try:
        for index, card in enumerate(due):
            try:
                population = await poketrace.get_population(card["poketrace_id"])
            except poketrace.PokeTraceRateLimited as exc:
                record["population_note"] = (
                    f"{len(due) - index} PSA population reports wait for the next refresh ({exc})"
                )
                break
            except poketrace.PokeTraceError as exc:
                _note(record, card, f"PokeTrace population: {exc}")
                continue

            saved[card["id"]] = {**(population or {"counts": None}), "fetched_at": now.isoformat()}
            if population:
                record["populations"] += 1
            _progress["done"] = index + 1
    finally:
        state_store.set(POPULATION_KEY, saved)


def start_grading_refresh() -> None:
    """Refreshes Grading Opportunities' PSA prices and populations in the
    background. Started by the daily GitHub Action
    (.github/workflows/grading-data.yml). Raises SyncBusy if any sync is
    already running."""
    if _progress["running"] or _sync_lock.locked():
        raise SyncBusy("A price sync is already running.")

    _progress.update(running=True, kind="grading_data", phase="grading", done=0, total=0)

    task = asyncio.create_task(_grading_refresh())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _grading_refresh() -> None:
    try:
        async with _syncing("grading_data"):
            record: dict[str, Any] = {
                "started_at": _now().isoformat(),
                "finished_at": None,
                "error": None,
                **_new_grading_record(),
            }

            state = _read_state() or {}
            state["grading_data"] = record
            _write_state(state)

            try:
                await _pull_grading_data(record)
            except Exception as exc:
                logger.exception("Grading data refresh failed")
                record["error"] = f"{type(exc).__name__}: {exc}"

            record["finished_at"] = _now().isoformat()
            state = _read_state() or {}
            state["grading_data"] = record
            _write_state(state)

            await _rebuild_cache()
    finally:
        _progress.update(running=False, phase=None)


def start_small_hits_sync() -> None:
    """Prices the cards in the Small Hits drawer, in the background. Only
    the SYNC SMALL HITS button starts this; no scheduled or other sync
    prices them. Raises SyncBusy if any sync is already running."""
    if _progress["running"] or _sync_lock.locked():
        raise SyncBusy("A price sync is already running.")

    # Claimed now, before the task gets to run, so a second click can't slip
    # in between.
    _progress.update(running=True, kind="small_hits", phase="raw", done=0, total=0)

    task = asyncio.create_task(_small_hits_sync())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _small_hits_sync() -> None:
    try:
        async with _syncing("small_hits"):
            record: dict[str, Any] = {
                "started_at": _now().isoformat(),
                "finished_at": None,
                "error": None,
                **_new_raw_record(),
            }

            state = _read_state() or {}
            state["small_hits"] = record
            _write_state(state)

            try:
                await _pull_raw(record, small_hits=True)
            except Exception as exc:
                logger.exception("Small hits sync failed")
                record["error"] = f"{type(exc).__name__}: {exc}"

            await _reclassify(record)

            record["finished_at"] = _now().isoformat()
            state = _read_state() or {}
            state["small_hits"] = record
            _write_state(state)

            await _rebuild_cache()
    finally:
        _progress.update(running=False, phase=None)


def get_status() -> dict[str, Any]:
    state = _read_state() or {}
    manual = state.get("manual")

    return {
        # Refresh Prices, which the scheduled GitHub Action also runs.
        "last_pull_at": manual["started_at"] if manual else None,
        "manual": manual,
        "pricecharting": state.get("pricecharting"),
        "small_hits": state.get("small_hits"),
        "grading_data": state.get("grading_data"),
        "syncing": _progress["running"],
        "progress": dict(_progress) if _progress["running"] else None,
        "manual_available_in": _manual_cooldown_remaining(),
        "quota": {
            "poketrace": poketrace.quota(),
            "pokemonpricetracker": pokemonpricetracker.remaining(),
        },
        "next_pull_at": next_slot(_now()).isoformat(),
    }
