"""Collection performance, accounted like a brokerage account.

Two different numbers come out of here:

- Raw value: what the cards you owned at a moment were worth at that moment.
  Adding a card raises it, removing one lowers it.
- Adjusted (performance) value: raw value minus the net value of cards added
  or removed since the start of the range. Cards entering or leaving are
  treated like deposits and withdrawals, so only price movement moves it.

For a range starting at t0:

    adjusted(t0) = raw(t0)
    adjusted(t)  = raw(t) - (value added - value removed in (t0, t])

An addition is valued at the card's market value the moment it joined, a
removal at its market value the moment it left. Percentages are
time-weighted returns: the range is split at every addition/removal and the
sub-period returns are chained, so a large addition late in a range can't
distort the percentage.

Ownership is time-aware: a card only counts while you actually held it, and a
removed card keeps the gains or losses it had while you owned it.

Ordering at a single moment: price observations at a moment apply first,
then additions/removals at that same moment, and a range includes events at
its start in its starting value.
"""

import bisect
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..config import settings
from .valuation import (
    estimate_from_sources,
    grade_label,
    is_auto_refreshed,
    is_manual_entry,
    is_variant_ambiguous,
)


# Chart ranges and how far back each looks. A range longer than the
# collection's history starts when the first card was added.
RANGES: list[tuple[str, timedelta | None]] = [
    ("1D", timedelta(days=1)),
    ("1W", timedelta(days=7)),
    ("1M", timedelta(days=30)),
    ("3M", timedelta(days=90)),
    ("1Y", timedelta(days=365)),
    ("ALL", None),
]

# Roughly how many points each range's chart gets.
POINTS_PER_RANGE = 120

# You add a card, then look up and enter its price. A manual price entered
# this soon after adding counts as the card's value when it joined the
# collection, not as a market move after it joined.
ENTRY_SETTLEMENT = timedelta(minutes=60)

# Adding a card fetches its price right away; one saved this soon after is
# that fetch, so it's the card's value when it joined (the nearest price at
# or just after acquisition), not a move after it.
ADD_FETCH_WINDOW = timedelta(minutes=2)

# Biggest winners and losers: the past week, top 3 of each.
MOVER_WINDOW = timedelta(days=7)

TOP_MOVER_COUNT = 3


def parse_ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        moment = value
    else:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)

    return moment


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _as_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def price_time(row: dict[str, Any]) -> datetime:
    """When a price joined the history: when it was saved here. A PokeTrace
    row's observed_at is when PokeTrace last updated that price, often hours
    or days before a sync fetched it; placing it there would file the move
    under an earlier day (so "Today" missed what today's sync found) and
    quietly rewrite days already shown. Rows without created_at (built in
    code, e.g. tests) use observed_at.

    Taken to the minute, so prices saved together - a card's TCGPlayer and
    eBay prices when it's added, a moment apart - count as one update,
    never as a brief eBay-only price."""
    return parse_ts(row.get("created_at") or row["observed_at"]).replace(second=0, microsecond=0)


class PriceSeries:
    """One card's market price for one grade over time.

    A step function that only changes when a price observation lands,
    valued by the same rule as the current price (newest value per source,
    manual entries win, median across sources), replayed at each moment.

    What the price was before it was first known:
    - Before the first observation, the first known price stands in, so a
      card added before anything priced it enters at its first price.
    - Your first manual entry for a grade supersedes every automated price
      before it: it corrects a guess (e.g. TCGGO's graded prices, which blend
      different prints) rather than recording a market move. Later manual
      entries are real changes from when you made them.
    """

    def __init__(
        self,
        snapshots: list[dict[str, Any]],
        grade: str,
        card: dict[str, Any] | None = None,
    ) -> None:
        variant = (card or {}).get("variant")
        ambiguous = is_variant_ambiguous(card)
        rows = sorted(
            (row for row in snapshots if row.get("grade") == grade),
            key=lambda row: (price_time(row), row.get("id") or 0),
        )

        # Only prices you typed in; a sync re-reading your PriceCharting page
        # is a market move, not a correction.
        self.manual_times = [
            price_time(row)
            for row in rows
            if is_manual_entry(row) and not is_auto_refreshed(row)
        ]
        self.observed_days = {price_time(row).date() for row in rows}
        self.times: list[datetime] = []
        self.values: list[float] = []

        first_manual = self.manual_times[0] if self.manual_times else None
        latest: dict[str, dict[str, Any]] = {}

        for row in rows:
            observed = price_time(row)
            latest[row["source"]] = row

            if first_manual is not None and observed < first_manual:
                continue

            estimate, _ = estimate_from_sources(latest.values(), grade, variant, ambiguous)
            if estimate is None:
                continue

            if self.times and self.times[-1] == observed:
                self.values[-1] = estimate
            else:
                self.times.append(observed)
                self.values.append(estimate)

    def at(self, moment: datetime) -> float | None:
        if not self.times:
            return None

        index = bisect.bisect_right(self.times, moment) - 1
        return self.values[max(index, 0)]


# Each card and grade's last PriceSeries, with the history it was built from.
_series_cache: dict[tuple[Any, str], tuple[Any, ...]] = {}


def price_series(
    snapshots: list[dict[str, Any]], grade: str, card: dict[str, Any] | None
) -> PriceSeries:
    """PriceSeries, reused while the card's history is the same list - which
    db.get_price_snapshots_for_cards replaces when a price is saved."""
    card_id = (card or {}).get("id")
    if card_id is None:
        return PriceSeries(snapshots, grade, card)

    basis = (len(snapshots), card.get("variant"), is_variant_ambiguous(card))
    cached = _series_cache.get((card_id, grade))
    if cached and cached[0] is snapshots and cached[1] == basis:
        return cached[2]

    series = PriceSeries(snapshots, grade, card)
    _series_cache[(card_id, grade)] = (snapshots, basis, series)
    return series


@dataclass
class Lot:
    """One collection_items row over its life: added once, then possibly
    more copies added (raising its quantity) or removed a few at a time."""

    lot_id: str
    card: dict[str, Any]
    grade: str
    added_at: datetime
    quantity: int
    removals: list[tuple[datetime, int]]
    series: PriceSeries
    add_event: dict[str, Any] | None = None
    remove_events: list[dict[str, Any]] = field(default_factory=list)
    # Copies added later by raising the quantity: (when, how many).
    additions: list[tuple[datetime, int]] = field(default_factory=list)
    addition_events: list[dict[str, Any]] = field(default_factory=list)
    entry_price: float | None = None
    entry_settled_at: datetime | None = None

    def __post_init__(self) -> None:
        settling = [
            moment
            for moment in self.series.manual_times
            if self.added_at < moment <= self.added_at + ENTRY_SETTLEMENT
        ]

        fetched = [
            moment
            for moment in self.series.times
            if self.added_at < moment <= self.added_at + ADD_FETCH_WINDOW
        ]

        if settling:
            # Until the price you entered right after adding lands, the card
            # is held at that price, so the addition is valued at it too.
            self.entry_settled_at = max(settling)
            self.entry_price = self.series.at(self.entry_settled_at)
        elif fetched:
            # Same for the price fetched when you added it.
            self.entry_settled_at = min(fetched)
            self.entry_price = self.series.at(self.entry_settled_at)
        else:
            self.entry_price = self.series.at(self.added_at)

    def held(self, moment: datetime, include_events_at_moment: bool = True) -> int:
        def happened(event_time: datetime) -> bool:
            return event_time < moment or (
                include_events_at_moment and event_time == moment
            )

        if not happened(self.added_at):
            return 0

        added = sum(qty for when, qty in self.additions if happened(when))
        removed = sum(qty for when, qty in self.removals if happened(when))
        return max(self.quantity + added - removed, 0)

    def price(self, moment: datetime) -> float | None:
        if self.entry_settled_at is not None and moment < self.entry_settled_at:
            return self.entry_price

        return self.series.at(moment)

    def flows(self):
        """(moment, signed market value) for the addition, each later
        addition of copies and each removal. A card with no price at all is
        worth 0 on both sides."""
        yield self.added_at, self.quantity * (self.price(self.added_at) or 0.0)

        for when, qty in self.additions:
            yield when, qty * (self.price(when) or 0.0)

        for when, qty in self.removals:
            yield when, -qty * (self.price(when) or 0.0)


class TotalHistory:
    """A part of the collection known only by its total over time: the
    sports cards (CardSight's terms rule out keeping their prices, so only
    the sports collection's total is recorded, after each change - see
    sports.record_value).

    Each row's flow is the part of its change that came from cards added,
    removed or revalued by you, booked like a lot's addition or removal; the
    rest is market movement. At a row's moment the market part applies
    first, then the flow, like price observations before additions."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.times: list[datetime] = []
        self.after: list[float] = []
        self.flow_at: list[float] = []

        for row in sorted(rows, key=lambda row: (parse_ts(row["recorded_at"]), row.get("id") or 0)):
            moment = parse_ts(row["recorded_at"])
            total = float(row["total_value"])
            flow = float(row.get("flow") or 0)

            if self.times and self.times[-1] == moment:
                self.after[-1] = total
                self.flow_at[-1] += flow
            else:
                self.times.append(moment)
                self.after.append(total)
                self.flow_at.append(flow)

        self.first = self.times[0] if self.times else None

    def value(self, moment: datetime, include_events_at_moment: bool = True) -> float:
        index = bisect.bisect_right(self.times, moment) - 1
        if index < 0:
            return 0.0
        if self.times[index] == moment and not include_events_at_moment:
            return self.after[index] - self.flow_at[index]
        return self.after[index]

    def flows(self):
        for moment, flow in zip(self.times, self.flow_at):
            if abs(flow) >= 0.005:
                yield moment, flow


SPORTS_SUMMARY = {
    "id": "sports",
    "name": "Sports cards",
    "card_number": None,
    "set_name": "Your whole sports collection",
    "variant": None,
    "rarity": None,
    "image_url": None,
}


# Cards listed under Biggest Portfolio Contributors, per range.
CONTRIBUTOR_COUNT = 10


def _card_summary(card: dict[str, Any]) -> dict[str, Any]:
    """The card fields the dashboard shows (name, set, image...)."""
    return {
        key: card.get(key)
        for key in ("id", "name", "card_number", "set_name", "variant", "rarity", "image_url")
    }


class Performance:
    """Raw value, flows and adjusted value for a set of lots, plus the
    sports collection's total (`totals`) when given."""

    def __init__(self, lots: list[Lot], totals: TotalHistory | None = None) -> None:
        self.lots = lots
        self.totals = totals if totals is not None and totals.first is not None else None

        flows: dict[datetime, float] = defaultdict(float)
        for lot in lots:
            for moment, amount in lot.flows():
                flows[moment] += amount
        if self.totals:
            for moment, amount in self.totals.flows():
                flows[moment] += amount

        self.flow_times = sorted(flows)
        self.flow_amounts = [flows[moment] for moment in self.flow_times]
        self.first_added = min(
            [lot.added_at for lot in lots] + ([self.totals.first] if self.totals else []),
            default=None,
        )
        self._build_value_steps()

    def _build_value_steps(self) -> None:
        """The lots' total value as a step function, so the chart's
        thousands of points don't each add up every lot."""
        changes: dict[datetime, float] = defaultdict(float)
        # The lots with an addition or removal at each moment.
        self._lots_at: dict[datetime, list[Lot]] = defaultdict(list)

        for lot in self.lots:
            moments = {lot.added_at, *(when for when, _ in lot.additions + lot.removals)}
            for moment in moments:
                self._lots_at[moment].append(lot)

            times = lot.series.times
            moments.update(times[bisect.bisect_right(times, lot.added_at):])
            if lot.entry_settled_at is not None:
                moments.add(lot.entry_settled_at)

            value = 0.0
            for moment in sorted(moments):
                current = lot.held(moment) * (lot.price(moment) or 0.0)
                if current != value:
                    changes[moment] += current - value
                    value = current

        self._step_times = sorted(changes)
        self._step_values: list[float] = []
        total = 0.0
        for moment in self._step_times:
            # Prices are whole cents; rounding keeps an emptied collection at
            # exactly 0.
            total = round(total + changes[moment], 4)
            self._step_values.append(total)

    def raw_value(self, moment: datetime, include_events_at_moment: bool = True) -> float:
        index = bisect.bisect_right(self._step_times, moment) - 1
        total = self._step_values[index] if index >= 0 else 0.0

        if not include_events_at_moment:
            for lot in self._lots_at.get(moment, ()):
                change = lot.held(moment) - lot.held(moment, include_events_at_moment=False)
                total -= change * (lot.price(moment) or 0.0)

        if self.totals:
            total += self.totals.value(moment, include_events_at_moment)
        return round(total, 4)

    def net_flows(self, start: datetime, end: datetime) -> float:
        """Value added minus value removed in (start, end]."""
        low = bisect.bisect_right(self.flow_times, start)
        high = bisect.bisect_right(self.flow_times, end)
        return sum(self.flow_amounts[low:high])

    def adjusted_value(
        self,
        start: datetime,
        moment: datetime,
        include_events_at_moment: bool = True,
    ) -> float:
        flows_through = moment if include_events_at_moment else moment - timedelta.resolution
        return self.raw_value(moment, include_events_at_moment) - self.net_flows(
            start, max(flows_through, start)
        )

    def attribution(self, start: datetime, end: datetime) -> dict[str, Any]:
        """Why the collection's value changed from `start` to `end`:

            total change = market movement + cards added + cards removed

        "Cards added" and "cards removed" (negative) are the ADD/REMOVE flows
        in (start, end], each at the card's market value when it happened -
        the same values the chart books them at - so buying a card is never
        counted as a gain and selling one never as a loss. A second copy is
        its own addition. "Market movement" is the rest: the price moves of
        cards while you held them, and only while you held them.

        Per card it's worked out the same way (value at the end - value at
        the start - that card's flows), so the contributors add up to the
        market movement."""
        added = 0.0
        removed = 0.0
        by_card: dict[tuple[Any, str], dict[str, Any]] = {}

        for lot in self.lots:
            lot_added = 0.0
            lot_removed = 0.0
            for moment, amount in lot.flows():
                if start < moment <= end:
                    if amount >= 0:
                        lot_added += amount
                    else:
                        lot_removed += amount

            held_at_start = lot.held(start)
            held_at_end = lot.held(end)
            if not (held_at_start or held_at_end or lot_added or lot_removed):
                continue  # not owned at any point in the range

            start_value = held_at_start * (lot.price(start) or 0.0)
            end_value = held_at_end * (lot.price(end) or 0.0)
            added += lot_added
            removed += lot_removed

            entry = by_card.setdefault(
                (lot.card.get("id"), lot.grade),
                {
                    "card": _card_summary(lot.card),
                    "grade": lot.grade,
                    "quantity": 0,
                    "market_change": 0.0,
                },
            )
            entry["quantity"] += held_at_end
            entry["market_change"] += end_value - start_value - lot_added - lot_removed

        if self.totals:
            # The sports collection is one entry: only its total is known.
            sports_added = sports_removed = 0.0
            for moment, amount in self.totals.flows():
                if start < moment <= end:
                    if amount >= 0:
                        sports_added += amount
                    else:
                        sports_removed += amount
            start_value = self.totals.value(start)
            end_value = self.totals.value(end)
            added += sports_added
            removed += sports_removed
            if start_value or end_value or sports_added or sports_removed:
                by_card[("sports", "SPORTS")] = {
                    "card": dict(SPORTS_SUMMARY),
                    "grade": "SPORTS",
                    "kind": "sports",
                    "quantity": 0,
                    "market_change": end_value - start_value - sports_added - sports_removed,
                }

        starting = self.raw_value(start)
        ending = self.raw_value(end)
        total = ending - starting

        # Ranked by dollars, not percent: a $2 card doubling contributes $2.
        contributors = sorted(
            (entry for entry in by_card.values() if abs(entry["market_change"]) >= 0.005),
            key=lambda entry: abs(entry["market_change"]),
            reverse=True,
        )[:CONTRIBUTOR_COUNT]
        for entry in contributors:
            entry["market_change"] = round(entry["market_change"], 2)

        return {
            "starting_value": round(starting, 2),
            "ending_value": round(ending, 2),
            "total_change": round(total, 2),
            "market_change": round(total - added - removed, 2),
            "acquisitions": round(added, 2),
            "removals": round(removed, 2),
            "contributors": contributors,
        }

    def report(self, start: datetime, end: datetime, step: timedelta) -> dict[str, Any]:
        """Chart points from start to end, and the range's performance."""
        samples = [start]
        moment = start + step
        while moment < end:
            samples.append(moment)
            moment += step
        if end > start:
            samples.append(end)

        sample_set = set(samples)
        low = bisect.bisect_right(self.flow_times, start)
        high = bisect.bisect_right(self.flow_times, end)
        flow_at = dict(zip(self.flow_times[low:high], self.flow_amounts[low:high]))

        start_value = self.raw_value(start)
        previous_after = start_value
        growth = 1.0
        cumulative = 0.0
        since_last_point = 0.0
        points: list[dict[str, Any]] = []

        for moment in sorted(sample_set | set(flow_at)):
            if moment == start:
                points.append(
                    _point(moment, start_value, 0.0, 0.0, start_value, growth)
                )
                continue

            # Time-weighted return: value just before this moment's additions/
            # removals, against value just after the previous moment's.
            before = self.raw_value(moment, include_events_at_moment=False)
            if previous_after > 0:
                growth *= before / previous_after

            flow = flow_at.get(moment, 0.0)
            cumulative += flow
            since_last_point += flow
            previous_after = self.raw_value(moment)

            if moment in sample_set:
                points.append(
                    _point(
                        moment,
                        previous_after,
                        since_last_point,
                        cumulative,
                        start_value,
                        growth,
                    )
                )
                since_last_point = 0.0

        # What the chart plots: the adjusted line shifted so it ends at the
        # current value. Same shape (only price moves change it), but the
        # hover values read like portfolio values instead of starting from
        # whatever the collection was worth at the range start.
        for point in points:
            point["value"] = round(point.pop("_adjusted") + cumulative, 2)

        last = points[-1]
        return {
            "start": _iso(start),
            "end": _iso(end),
            "start_value": round(start_value, 2),
            "end_raw_value": last["raw_value"],
            "end_adjusted_value": last["adjusted_value"],
            "end_value": last["value"],
            "net_flows": round(cumulative, 2),
            "change": last["change"],
            "change_pct": last["change_pct"],
            "points": points,
        }


def _point(
    moment: datetime,
    raw: float,
    net_flow: float,
    cumulative: float,
    start_value: float,
    growth: float,
) -> dict[str, Any]:
    adjusted = raw - cumulative
    return {
        "timestamp": _iso(moment),
        "raw_value": round(raw, 2),
        "net_flow": round(net_flow, 2),
        "cumulative_net_flow": round(cumulative, 2),
        "adjusted_value": round(adjusted, 2),
        "_adjusted": adjusted,
        "change": round(adjusted - start_value, 2),
        "change_pct": round((growth - 1) * 100, 2),
    }


def _step(span: timedelta) -> timedelta:
    hours = max(1, math.ceil(span.total_seconds() / 3600 / POINTS_PER_RANGE))
    return timedelta(hours=hours)


def build_lots(
    items: list[dict[str, Any]],
    events: list[dict[str, Any]],
    cards: dict[str, dict[str, Any]],
    snapshots_by_card: dict[str, list[dict[str, Any]]],
) -> tuple[list[Lot], int]:
    """Lots from the ADD/REMOVE history plus the current collection rows.

    A current row with no ADD event predates event tracking (or the events
    table isn't set up yet): its creation time is when it was added, and its
    current quantity plus anything since removed is what was added. Returns
    the lots and how many recorded lots couldn't be valued (no ADD and no
    current row, or a missing card)."""
    history: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"add": None, "removes": [], "increases": []}
    )

    for event in sorted(
        events,
        key=lambda row: (parse_ts(row["occurred_at"]), row.get("id") or 0),
    ):
        record = history[event["collection_item_id"]]
        if event["event_type"] == "ADD":
            record["add"] = record["add"] or event
        elif event["event_type"] == "INCREASE":
            record["increases"].append(event)
        else:
            record["removes"].append(event)

    items_by_id = {item["id"]: item for item in items}
    lot_ids = list(items_by_id) + [lot_id for lot_id in history if lot_id not in items_by_id]

    series_by_key: dict[tuple[str, str], PriceSeries] = {}
    lots: list[Lot] = []
    skipped = 0

    for lot_id in lot_ids:
        record = history.get(lot_id) or {"add": None, "removes": [], "increases": []}
        add = record["add"]
        item = items_by_id.get(lot_id)
        removed = sum(int(event["quantity"]) for event in record["removes"])
        increased = sum(int(event["quantity"]) for event in record["increases"])

        if add is not None:
            card_id = add["card_id"]
            grade = add["grade"]
            added_at = parse_ts(add["occurred_at"])
            quantity = int(add["quantity"])
        elif item is not None:
            card_id = item["card_id"]
            grade = item["ownership_grade"]
            added_at = parse_ts(item["created_at"])
            quantity = int(item["quantity"]) + removed - increased
        else:
            skipped += 1
            continue

        card = cards.get(card_id)
        if card is None:
            skipped += 1
            continue

        key = (card_id, grade)
        if key not in series_by_key:
            series_by_key[key] = price_series(snapshots_by_card.get(card_id, []), grade, card)

        lots.append(
            Lot(
                lot_id=lot_id,
                card=card,
                grade=grade,
                added_at=added_at,
                quantity=quantity,
                removals=[
                    (parse_ts(event["occurred_at"]), int(event["quantity"]))
                    for event in record["removes"]
                ],
                series=series_by_key[key],
                add_event=add,
                remove_events=record["removes"],
                additions=[
                    (parse_ts(event["occurred_at"]), int(event["quantity"]))
                    for event in record["increases"]
                ],
                addition_events=record["increases"],
            )
        )

    return lots, skipped


def lot_price(
    snapshots: list[dict[str, Any]],
    grade: str,
    added_at: Any,
    moment: Any,
    card: dict[str, Any] | None = None,
) -> float | None:
    """Market value per card of a lot at `moment`, valued exactly the way
    the performance history values it (used to record ADD/REMOVE events)."""
    lot = Lot(
        lot_id="",
        card={},
        grade=grade,
        added_at=parse_ts(added_at),
        quantity=0,
        removals=[],
        series=PriceSeries(snapshots, grade, card),
    )
    return lot.price(parse_ts(moment))


def _event_log(lots: list[Lot]) -> list[dict[str, Any]]:
    """Every addition/removal and the value it was booked at, for auditing.

    valuation_basis says where that value came from:
    - recorded: the market value stored when the event happened.
    - settled: the price you entered within ENTRY_SETTLEMENT of adding it.
    - restated: differs from the stored value because a later first manual
      entry corrected the automated price it was recorded at.
    - price_history: nothing was stored (backfilled or unpriced at the
      time), so it's the market value from price history at that moment.
    """
    log = []

    for lot in lots:
        entries = (
            [("ADD", lot.added_at, lot.quantity, lot.add_event)]
            + [
                ("INCREASE", when, qty, event)
                for (when, qty), event in zip(lot.additions, lot.addition_events)
            ]
            + [
                ("REMOVE", when, qty, event)
                for (when, qty), event in zip(lot.removals, lot.remove_events)
            ]
        )

        for kind, when, qty, stored in entries:
            price = lot.price(when)
            recorded = _as_float(stored.get("market_value_per_card")) if stored else None

            if kind == "ADD" and lot.entry_settled_at is not None:
                basis = "settled"
            elif recorded is None:
                basis = "price_history"
            elif price is not None and abs(price - recorded) < 0.005:
                basis = "recorded"
            else:
                basis = "restated"

            sign = -1 if kind == "REMOVE" else 1
            log.append(
                {
                    "timestamp": _iso(when),
                    "event_type": kind,
                    "lot_id": lot.lot_id,
                    "card_id": lot.card.get("id"),
                    "card_name": lot.card.get("name"),
                    "grade": lot.grade,
                    "quantity": qty,
                    "market_value_per_card": round(price, 2) if price is not None else None,
                    "recorded_market_value_per_card": recorded,
                    "flow_value": round(sign * qty * (price or 0.0), 2),
                    "valuation_basis": basis,
                    "recorded_by": stored.get("recorded_by") if stored else "synthesized",
                }
            )

    log.sort(key=lambda row: row["timestamp"])
    return log


def _weekly_movers(lots: list[Lot], now: datetime) -> dict[str, list[dict[str, Any]]]:
    """The cards that gained and lost the most value over the past week, as
    {"winners": [...], "losers": [...]}, each ranked by dollar change of the
    copies you hold. Only the part of the week you've owned a card counts."""
    moves = []

    for lot in lots:
        held = lot.held(now)
        now_price = lot.price(now)
        start_price = lot.price(max(now - MOVER_WINDOW, lot.added_at))
        if not held or now_price is None or start_price is None:
            continue

        change = round((now_price - start_price) * held, 2)
        if change == 0:
            continue

        moves.append(
            {
                "card": lot.card,
                "grade": lot.grade,
                "quantity": held,
                "value_each": round(now_price, 2),
                "current_value": round(now_price * held, 2),
                "change": change,
                "change_pct": (
                    round((now_price - start_price) / start_price * 100, 2)
                    if start_price
                    else None
                ),
            }
        )

    moves.sort(key=lambda move: move["change"])
    return {
        "winners": [move for move in reversed(moves) if move["change"] > 0][:TOP_MOVER_COUNT],
        "losers": [move for move in moves if move["change"] < 0][:TOP_MOVER_COUNT],
    }


def _sync_changes(
    lots: list[Lot],
    snapshots_by_card: dict[str, list[dict[str, Any]]],
    syncs: list[dict[str, Any]] | None,
    now: datetime,
) -> dict[str, Any] | None:
    """What the latest syncs changed, in lists that never replace each
    other: "prices" (raw cards, from the last price sync), "graded" (graded
    cards, from the last Refresh Graded Cards) and "small_hits" (from the
    last SYNC SMALL HITS, which prices only small hits). Each is None until
    that kind of sync has finished; the whole result is None before any."""
    if not syncs:
        return None

    # Several collection rows of the same card and grade are one entry.
    held: dict[tuple[str, str], list[Lot]] = defaultdict(list)
    for lot in lots:
        if lot.held(now):
            held[(lot.card["id"], lot.grade)].append(lot)

    latest = {sync["kind"]: sync for sync in syncs}
    return {
        "prices": _changes_in_sync(
            held, snapshots_by_card, latest.get("prices"), now, graded=False
        ),
        "graded": _changes_in_sync(
            held, snapshots_by_card, latest.get("graded"), now, graded=True
        ),
        "small_hits": _changes_in_sync(
            held, snapshots_by_card, latest.get("small_hits"), now, graded=None
        ),
    }


# Each card and grade's price before and after the last sync of each kind,
# with the history it was worked out from.
_sync_price_cache: dict[tuple[Any, ...], tuple[Any, ...]] = {}


def _prices_around_sync(
    history: list[dict[str, Any]],
    grade: str,
    card: dict[str, Any],
    kind: Any,
    start: datetime,
    end: datetime,
    now: datetime,
) -> tuple[float | None, float | None] | None:
    """The price from rows saved before the sync, and including the sync's;
    None when it saved none."""
    key = (card["id"], grade, kind)
    basis = (len(history), card.get("variant"), is_variant_ambiguous(card), start, end)
    cached = _sync_price_cache.get(key)
    if cached and cached[0] is history and cached[1] == basis:
        return cached[2]

    rows = [
        (parse_ts(row.get("created_at") or row["observed_at"]), row)
        for row in history
        if row.get("grade") == grade
    ]
    prices = None
    if any(start <= saved <= end for saved, _ in rows):
        prices = (
            PriceSeries([row for saved, row in rows if saved < start], grade, card).at(now),
            PriceSeries([row for saved, row in rows if saved <= end], grade, card).at(now),
        )

    _sync_price_cache[key] = (history, basis, prices)
    return prices


def _changes_in_sync(
    held: dict[tuple[str, str], list[Lot]],
    snapshots_by_card: dict[str, list[dict[str, Any]]],
    sync: dict[str, Any] | None,
    now: datetime,
    graded: bool | None,
) -> dict[str, Any] | None:
    """Every raw (graded=False), graded (True) or any (None) card you hold
    whose price `sync` changed, largest move first.

    A sync's prices are the rows saved while it ran (created_at - a
    PokeTrace row's observed_at is when PokeTrace last updated it, which can
    predate the sync). Before = the price from rows saved earlier, after =
    including the sync's rows. A card the sync re-priced at the same value,
    or priced for the first time, isn't a change."""
    if sync is None:
        return None

    start = parse_ts(sync["started_at"])
    end = parse_ts(sync["finished_at"])

    changes = []
    for (card_id, grade), group in held.items():
        if graded is not None and (grade != "RAW") != graded:
            continue

        card = group[0].card
        prices = _prices_around_sync(
            snapshots_by_card.get(card_id, []), grade, card, sync["kind"], start, end, now
        )
        if prices is None:
            continue

        before, after = prices
        if before is None or after is None or round(after - before, 2) == 0:
            continue

        quantity = sum(lot.held(now) for lot in group)
        changes.append(
            {
                "card": card,
                "grade": grade,
                "quantity": quantity,
                "previous_each": round(before, 2),
                "value_each": round(after, 2),
                "change": round((after - before) * quantity, 2),
                "change_pct": round((after - before) / before * 100, 2) if before else None,
            }
        )

    changes.sort(key=lambda change: abs(change["change"]), reverse=True)
    return {
        "started_at": _iso(start),
        "finished_at": _iso(end),
        # A later sync of this kind that changed nothing (see
        # price_sync.last_finished_syncs).
        "checked_at": _iso(parse_ts(sync["checked_at"])) if sync.get("checked_at") else None,
        "net_change": round(sum(change["change"] for change in changes), 2),
        "changes": changes,
    }


def build_dashboard(
    items: list[dict[str, Any]],
    events: list[dict[str, Any]],
    cards: dict[str, dict[str, Any]],
    snapshots_by_card: dict[str, list[dict[str, Any]]],
    now: datetime | None = None,
    events_recorded: bool = True,
    last_syncs: list[dict[str, Any]] | None = None,
    sports_history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """`last_syncs`: the latest finished sync of each kind, as
    price_sync.last_finished_syncs() returns them. `sports_history`: the
    sports collection's totals over time (sports.history_rows), counted in
    the value, chart and performance numbers."""
    now = now or datetime.now(timezone.utc)
    lots, skipped = build_lots(items, events, cards, snapshots_by_card)
    performance = Performance(lots, TotalHistory(sports_history or []))

    ranges: dict[str, Any] = {}
    if performance.first_added is not None:
        first_added = min(performance.first_added, now)

        for key, duration in RANGES:
            if duration is None:
                start = first_added
            elif key == "1D":
                start = max(start_of_today(now), first_added)
            else:
                start = max(now - duration, first_added)

            ranges[key] = performance.report(start, now, _step(now - start))
            ranges[key]["attribution"] = {
                **performance.attribution(start, now),
                # Market performance as a percent: the chart's time-weighted
                # return, which additions and removals don't move.
                "market_change_pct": ranges[key]["change_pct"],
            }
    else:
        for key, _ in RANGES:
            ranges[key] = {"points": [], "change": None, "change_pct": None}

    return {
        "current_total_value": round(performance.raw_value(now), 2),
        "ranges": ranges,
        "weekly_movers": _weekly_movers(lots, now),
        "last_sync": _sync_changes(lots, snapshots_by_card, last_syncs, now),
        "events": _event_log(lots),
        "tracking": {
            "events_recorded": events_recorded,
            "lots_without_recorded_add": sum(1 for lot in lots if lot.add_event is None),
            "lots_skipped": skipped,
            "tracked_since": (
                _iso(performance.first_added) if performance.first_added else None
            ),
        },
    }


def value_change(
    snapshots: list[dict[str, Any]],
    grade: str,
    days_back: int = 7,
    now: datetime | None = None,
    card: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """How the market price of `grade` - the grade you own - moved over the
    last `days_back` days. Never substitutes another grade: a PSA 10 with no
    PSA 10 history reports that, not the raw card's movement."""
    now = now or datetime.now(timezone.utc)
    return _change(PriceSeries(snapshots, grade, card), grade, days_back, now)


# The per-card change windows shown in the collection.
CHANGE_WINDOWS = {"1D": 1, "1W": 7, "1M": 30}


def start_of_today(now: datetime) -> datetime:
    """Midnight at the start of `now`'s day, in your time zone (the one the
    sync schedule uses). "1D" means today: midnight until now."""
    local = now.astimezone(ZoneInfo(settings.refresh_timezone))
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


def value_changes(
    snapshots: list[dict[str, Any]],
    grade: str,
    now: datetime | None = None,
    card: dict[str, Any] | None = None,
    added_at: Any = None,
) -> dict[str, dict[str, Any]]:
    """value_change for each of CHANGE_WINDOWS, from one price history,
    plus "ADDED" (the change since `added_at`) when it's given."""
    now = now or datetime.now(timezone.utc)
    series = price_series(snapshots, grade, card)
    changes = {
        name: _change(
            series, grade, days, now, start_of_today(now) if name == "1D" else None
        )
        for name, days in CHANGE_WINDOWS.items()
    }

    if added_at is not None:
        changes["ADDED"] = _change_since_added(series, grade, parse_ts(added_at), now)

    return changes


def _change_since_added(
    series: PriceSeries, grade: str, added_at: datetime, now: datetime
) -> dict[str, Any]:
    """From the price the card entered your collection at (the same entry
    price the performance history books it at) to now."""
    lot = Lot(
        lot_id="",
        card={},
        grade=grade,
        added_at=added_at,
        quantity=0,
        removals=[],
        series=series,
    )
    entry = lot.entry_price
    current = series.at(now)
    has_price = entry is not None and current is not None

    result = {
        "grade": grade,
        "grade_label": grade_label(grade),
        "added_at": added_at.isoformat(),
        "has_price": has_price,
        "has_history": has_price,
        "since": None,
        "change": None,
        "change_pct": None,
    }

    if has_price:
        change = round(current - entry, 2)
        result["change"] = change
        result["change_pct"] = round((change / entry) * 100, 2) if entry else None

    return result


def _change(
    series: PriceSeries,
    grade: str,
    days_back: int,
    now: datetime,
    start: datetime | None = None,
) -> dict[str, Any]:
    start = start or now - timedelta(days=days_back)
    current = series.at(now)
    past = series.at(start)
    has_price = current is not None and past is not None

    result = {
        "grade": grade,
        "grade_label": grade_label(grade),
        "window_days": days_back,
        "has_price": has_price,
        # False while there's only one day of prices for this grade, so a $0
        # change means "no history yet" rather than "hasn't moved".
        "has_history": has_price and len(series.observed_days) > 1,
        # When prices only go back part of the window: the change is then
        # measured from the first price, at this time.
        "since": (
            series.times[0].isoformat()
            if series.times and series.times[0] > start
            else None
        ),
        "change": None,
        "change_pct": None,
    }

    if has_price:
        change = round(current - past, 2)
        result["change"] = change
        result["change_pct"] = round((change / past) * 100, 2) if past else None

    return result
