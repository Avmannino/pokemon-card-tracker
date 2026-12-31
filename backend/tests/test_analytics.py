"""Portfolio value attribution and grading opportunities.

Run from backend/:  python -m unittest discover -t . -s tests -v
"""

import unittest
from datetime import datetime, timedelta, timezone

from unittest import mock

from app.services import grading, price_sync
from app.services.portfolio import (
    Lot,
    Performance,
    PriceSeries,
    build_dashboard,
    start_of_today,
    value_changes,
)
from app.services.valuation import build_market_values


T0 = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)

# Where Grading Opportunities' PriceCharting prices were saved, before it
# started refusing automated requests (still in the database).
PRICE_GUIDE_SOURCE = "PriceCharting price guide"


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def lot(lot_id, prices, added, quantity=1, removals=(), card_id=None):
    """prices: [(hours, value)] for the card's market price over time."""
    series = PriceSeries(
        [
            {"grade": "RAW", "source": "market", "value": value,
             "observed_at": at(hours).isoformat(), "metadata": {}}
            for hours, value in prices
        ],
        "RAW",
    )
    return Lot(
        lot_id=lot_id,
        card={"id": card_id or lot_id, "name": card_id or lot_id},
        grade="RAW",
        added_at=at(added),
        quantity=quantity,
        removals=[(at(hours), qty) for hours, qty in removals],
        series=series,
    )


class Attribution(unittest.TestCase):
    def attribute(self, lots, start=0, end=20):
        return Performance(lots).attribution(at(start), at(end))

    def assertSplit(self, result, total, market, added, removed):
        self.assertAlmostEqual(result["total_change"], total)
        self.assertAlmostEqual(result["market_change"], market)
        self.assertAlmostEqual(result["acquisitions"], added)
        self.assertAlmostEqual(result["removals"], removed)

    def test_1_adding_a_card_is_not_a_gain(self):
        result = self.attribute([
            lot("A", [(0, 1000)], added=0),
            lot("B", [(0, 100)], added=10),
        ])
        self.assertSplit(result, total=100, market=0, added=100, removed=0)

    def test_2_price_rise_of_a_held_card_is_market(self):
        result = self.attribute([lot("A", [(0, 100), (10, 120)], added=0)])
        self.assertSplit(result, total=20, market=20, added=0, removed=0)

    def test_3_added_at_its_value_then_rises(self):
        result = self.attribute([lot("B", [(0, 100), (10, 130)], added=5)])
        self.assertSplit(result, total=130, market=30, added=100, removed=0)

    def test_4_removal_is_not_a_market_loss(self):
        result = self.attribute([
            lot("A", [(0, 1000)], added=0),
            lot("C", [(0, 50)], added=0, removals=[(10, 1)]),
        ])
        self.assertSplit(result, total=-50, market=0, added=0, removed=-50)

    def test_5_second_copy_is_an_acquisition(self):
        # The app books another copy as its own lot.
        result = self.attribute([
            lot("first", [(0, 100), (15, 110)], added=0, card_id="X"),
            lot("second", [(0, 100), (15, 110)], added=10, card_id="X"),
        ])
        # +100 for the second copy; then +$10 on each of the two copies.
        self.assertSplit(result, total=120, market=20, added=100, removed=0)
        [contributor] = result["contributors"]
        self.assertEqual(contributor["quantity"], 2)
        self.assertAlmostEqual(contributor["market_change"], 20)

    def test_6_only_movement_after_acquisition_counts(self):
        # It rose 100 -> 150 before you bought it, then to 160.
        result = self.attribute([lot("B", [(0, 100), (5, 150), (15, 160)], added=10)])
        self.assertSplit(result, total=160, market=10, added=150, removed=0)

    def test_removed_cards_stop_counting(self):
        result = self.attribute([
            lot("C", [(0, 50), (15, 80)], added=0, removals=[(10, 1)]),
        ])
        self.assertSplit(result, total=-50, market=0, added=0, removed=-50)

    def test_contributors_rank_by_dollars_not_percent(self):
        result = self.attribute([
            lot("cheap", [(0, 2), (10, 4)], added=0),
            lot("pricey", [(0, 300), (10, 330)], added=0),
            lot("faller", [(0, 50), (10, 45)], added=0),
        ])
        self.assertEqual(
            [(c["card"]["id"], c["market_change"]) for c in result["contributors"]],
            [("pricey", 30), ("faller", -5), ("cheap", 2)],
        )

    def test_matches_the_charts_market_change(self):
        lots = [
            lot("A", [(0, 700), (40, 625)], added=0),
            lot("B", [(0, 500), (20, 550)], added=10),
            lot("C", [(0, 300)], added=0, removals=[(30, 1)]),
        ]
        performance = Performance(lots)
        result = performance.attribution(at(0), at(50))
        chart = performance.report(at(0), at(50), timedelta(hours=1))
        self.assertAlmostEqual(result["market_change"], chart["change"])
        # $1,000 (A 700 + C 300) -> $1,175 (A 625 + B 550): B added at 500
        # and rose 50, C left at 300, A fell 75.
        self.assertSplit(result, total=175, market=-25, added=500, removed=-300)


def entry(raw, psa9, psa10, sales=5, card_id="c1"):
    def value(amount):
        return {"value": amount, "method": "graded_sales_median", "summary": None,
                "as_of": "2026-10-24T00:00:00+00:00", "sales": sales if amount is not None else None}

    return {
        "collection_item_id": f"item-{card_id}",
        "card": {"id": card_id, "name": card_id},
        "language": "English",
        "quantity": 1,
        "small_hit": False,
        "raw": {**value(raw), "method": "tcgplayer"},
        "psa9": value(psa9),
        "psa10": value(psa10),
    }


class GradingOpportunities(unittest.TestCase):
    def test_spec_example(self):
        result = grading.evaluate(entry(raw=10, psa9=20, psa10=150), grading_cost=30)
        self.assertTrue(result["available"])
        self.assertEqual(result["psa10_multiple"], 15.0)
        self.assertEqual(result["psa10_net"], 110)
        self.assertEqual(result["psa9_net"], -20)
        self.assertEqual(result["psa10_premium"], 140)
        self.assertEqual(result["psa10_premium_pct"], 1400.0)
        # No population report: a PSA 9 that loses money is High Risk.
        self.assertEqual(result["label"], "High Risk")
        self.assertIn("chance of a 10 is unknown", result["risk_note"])

    def test_psa9_that_covers_costs_is_a_safer_candidate(self):
        result = grading.evaluate(entry(raw=25, psa9=75, psa10=180), grading_cost=30)
        # 60 x 125/150 = 50 upside, 30 safety (75 >= 55), 10 data.
        self.assertEqual(result["score"], 90)
        self.assertEqual(result["label"], "Excellent Opportunity")

    def test_not_worth_grading_when_psa10_doesnt_pay(self):
        result = grading.evaluate(entry(raw=40, psa9=45, psa10=60), grading_cost=30)
        self.assertEqual(result["label"], "Not Worth Grading")

    def test_missing_graded_prices_are_unavailable(self):
        result = grading.evaluate(entry(raw=10, psa9=None, psa10=None), grading_cost=30)
        self.assertFalse(result["available"])
        self.assertIn("Graded pricing unavailable", result["unavailable_reason"])
        self.assertIsNone(result["psa10_net"])

    def test_zero_raw_value_is_unavailable(self):
        result = grading.evaluate(entry(raw=0, psa9=20, psa10=150), grading_cost=30)
        self.assertFalse(result["available"])

    def test_unknown_psa9_without_a_population_is_not_enough_data(self):
        result = grading.evaluate(entry(raw=10, psa9=None, psa10=150), grading_cost=30)
        self.assertEqual(result["label"], "Not Enough Data")
        self.assertIsNone(result["psa9_net"])

    def test_good_odds_outweigh_a_small_psa9_loss(self):
        # Radiant Jirachi: a PSA 9 loses $3.51, but 57% of copies get a 10.
        population = [0, 0, 0, 0, 1, 2, 5, 40, 382, 567]
        result = grading.evaluate(
            {**entry(raw=2.31, psa9=28.8, psa10=150.34), "psa_population": population}, grading_cost=30
        )
        self.assertEqual(result["psa9_net"], -3.51)
        # 45.5% x 150.34 + 38.3% x 28.80 + 16.2% x 2.31 - 2.31 - 30 (a 10 at 80% of 567/997).
        self.assertEqual((result["psa10_chance"], result["psa9_chance"]), (45.5, 38.3))
        self.assertEqual(result["expected_net"], 47.5)
        self.assertNotEqual(result["label"], "High Risk")
        self.assertIn("PSA 9 would lose $3.51", result["risk_note"])

    def test_expected_loss_or_a_bad_psa9_is_high_risk(self):
        # Rarely gets a 10: grading loses money on average.
        rare_gem = {**entry(raw=20, psa9=40, psa10=200), "psa_population": [0] * 7 + [60, 35, 5]}
        result = grading.evaluate(rare_gem, grading_cost=30)
        self.assertLess(result["expected_net"], 0)
        self.assertEqual(result["label"], "High Risk")
        self.assertIn("Expected to lose money", result["risk_note"])

        # Expected to net a little, but not enough to be worth the risk.
        thin = {**entry(raw=5, psa9=20, psa10=118), "psa_population": [0] * 7 + [30, 40, 30]}
        result = grading.evaluate(thin, grading_cost=30)
        self.assertTrue(0 < result["expected_net"] < 6)
        self.assertEqual(result["label"], "High Risk")
        self.assertIn("about break even", result["risk_note"])

        # Good odds, but a PSA 9 gives back under half of raw + grading.
        bad_nine = {**entry(raw=40, psa9=30, psa10=900), "psa_population": [0] * 8 + [50, 50]}
        result = grading.evaluate(bad_nine, grading_cost=30)
        self.assertGreater(result["expected_net"], 0)
        self.assertEqual(result["label"], "High Risk")
        self.assertIn("only 43%", result["risk_note"])

    def test_variant_mismatch_never_borrows_another_variants_price(self):
        # TCGGO's PSA 10 sales for a product shared by Holo and Reverse Holo.
        card = {
            "id": "rh", "name": "Gengar", "variant": "Reverse_Holofoil",
            "variant_siblings": {"variants": [{"variant": "Holofoil"}, {"variant": "Reverse_Holofoil"}]},
        }
        snapshots = [
            {"grade": "PSA_10", "source": "eBay graded sold median (via TCGGO)", "value": 233.0,
             "observed_at": at(0).isoformat(), "metadata": {"provider": "TCGGO", "sample_size": 5}},
            {"grade": "RAW", "source": "TCGPlayer raw market (via PokeTrace)", "value": 12.0,
             "observed_at": at(0).isoformat(),
             "metadata": {"provider": "PokeTrace", "underlying_source": "tcgplayer", "variant": "Reverse_Holofoil"}},
        ]
        item = {"id": "i1", "card": card, "ownership_grade": "RAW", "quantity": 1,
                "market_values": build_market_values(snapshots, card)}

        [only] = grading.inputs_from_collection([item])
        result = grading.evaluate(only, grading_cost=30)
        self.assertFalse(result["available"])
        self.assertIsNone(result["psa10_value"])

    def test_graded_items_are_excluded_and_copies_are_one_row(self):
        items = [
            {"id": "a", "card": {"id": "c1", "name": "c1"}, "ownership_grade": "RAW", "quantity": 1, "market_values": {}},
            {"id": "b", "card": {"id": "c1", "name": "c1"}, "ownership_grade": "RAW", "quantity": 2, "market_values": {}},
            {"id": "c", "card": {"id": "c2", "name": "c2"}, "ownership_grade": "PSA_10", "quantity": 1, "market_values": {}},
        ]
        inputs = grading.inputs_from_collection(items)
        self.assertEqual([(i["card"]["id"], i["quantity"]) for i in inputs], [("c1", 3)])

    def test_gem_rate_scales_the_psa10_upside(self):
        # 25% of 40 graded got a 10: the upside counts half (25% / 50%).
        scarce = {**entry(raw=25, psa9=75, psa10=180), "psa_population": [0] * 7 + [10, 20, 10]}
        result = grading.evaluate(scarce, grading_cost=30)
        # 50 upside x 0.5 = 25, plus 30 safety and 10 data.
        self.assertEqual(result["score"], 65)
        self.assertEqual(result["label"], "Strong Opportunity")
        self.assertEqual((result["gem_rate"], result["psa_graded"], result["psa10_population"]), (25.0, 40, 10))
        self.assertIn("25% of PSA-graded copies got a 10", result["score_parts"][0]["detail"])

        # 50% or more keeps full credit.
        common = {**entry(raw=25, psa9=75, psa10=180), "psa_population": [0] * 8 + [15, 25]}
        self.assertEqual(grading.evaluate(common, grading_cost=30)["score"], 90)

    def test_too_few_graded_or_no_population_leaves_the_score_alone(self):
        for population in (None, [0] * 8 + [9, 1]):
            result = grading.evaluate(
                {**entry(raw=25, psa9=75, psa10=180), "psa_population": population}, grading_cost=30
            )
            self.assertEqual(result["score"], 90)
            self.assertIsNone(result["gem_rate"])

    def test_population_only_from_the_page_the_card_is_linked_to(self):
        link = "https://www.pricecharting.com/game/pokemon-evolving-skies/umbreon-vmax-215"

        def snapshot(page, population):
            return {"grade": "PSA_10", "source": PRICE_GUIDE_SOURCE, "value": 1.0,
                    "observed_at": at(0).isoformat(),
                    "metadata": {"page_url": page, "psa_population": population}}

        item = {"id": "i1", "ownership_grade": "RAW", "quantity": 1, "market_values": {},
                "card": {"id": "c1", "name": "c1", "marketplace_urls": {"pricecharting_url": link + "?q=x"}}}
        history = {"c1": [snapshot(link, [1] * 10), snapshot(link.replace("215", "95"), [2] * 10)]}

        [only] = grading.inputs_from_collection([item], history)
        self.assertEqual(only["psa_population"], [1] * 10)

    def test_report_puts_available_opportunities_first(self):
        report = grading.report(
            [entry(raw=10, psa9=None, psa10=None, card_id="none"),
             entry(raw=10, psa9=20, psa10=150, card_id="some")],
            grading_cost=30,
        )
        self.assertEqual([row["card"]["id"] for row in report["opportunities"]], ["some", "none"])
        self.assertEqual(report["available"], 1)


class TodayWindow(unittest.TestCase):
    # 10:00 AM Eastern on Jan 2 (the schedule's time zone).
    NOW = datetime(2026, 1, 2, 15, tzinfo=timezone.utc)

    def snapshots(self):
        return [
            {"grade": "RAW", "source": "market", "value": value,
             "observed_at": moment.isoformat(), "metadata": {}}
            for moment, value in (
                (datetime(2026, 1, 1, 20, tzinfo=timezone.utc), 100),  # 3 PM yesterday
                (datetime(2026, 1, 2, 4, tzinfo=timezone.utc), 110),   # 11 PM yesterday
                (datetime(2026, 1, 2, 13, tzinfo=timezone.utc), 120),  # 8 AM today
            )
        ]

    def test_1d_starts_at_midnight_not_24_hours_ago(self):
        self.assertEqual(
            start_of_today(self.NOW), datetime(2026, 1, 2, 5, tzinfo=timezone.utc)
        )
        changes = value_changes(self.snapshots(), "RAW", now=self.NOW)
        # Against 11 PM's $110 (the price at midnight), not 24 hours ago's $100.
        self.assertEqual(changes["1D"]["change"], 10)
        self.assertEqual(changes["1W"]["change"], 20)

    def test_dashboard_1d_range_is_today(self):
        items = [{"id": "i1", "card_id": "c1", "ownership_grade": "RAW", "quantity": 1,
                  "created_at": datetime(2026, 1, 1, 20, tzinfo=timezone.utc).isoformat()}]
        result = build_dashboard(
            items, [], {"c1": {"id": "c1", "name": "c1"}}, {"c1": self.snapshots()}, now=self.NOW
        )
        self.assertEqual(result["ranges"]["1D"]["change"], 10)
        self.assertEqual(result["ranges"]["1D"]["attribution"]["market_change"], 10)


class PricesCountWhenSynced(unittest.TestCase):
    def test_a_price_synced_today_counts_today_even_if_dated_yesterday(self):
        now = datetime(2026, 1, 2, 15, tzinfo=timezone.utc)  # 10 AM Eastern
        snapshots = [
            {"grade": "RAW", "source": "market", "value": 100,
             "observed_at": datetime(2026, 1, 1, 13, tzinfo=timezone.utc).isoformat(),
             "created_at": datetime(2026, 1, 1, 13, tzinfo=timezone.utc).isoformat(),
             "metadata": {}},
            # PokeTrace updated it at 11 PM yesterday; this morning's sync fetched it.
            {"grade": "RAW", "source": "market", "value": 98,
             "observed_at": datetime(2026, 1, 2, 4, tzinfo=timezone.utc).isoformat(),
             "created_at": datetime(2026, 1, 2, 13, tzinfo=timezone.utc).isoformat(),
             "metadata": {}},
        ]
        self.assertEqual(value_changes(snapshots, "RAW", now=now)["1D"]["change"], -2)


class QuantityIncreases(unittest.TestCase):
    def test_extra_copies_are_acquisitions_not_gains(self):
        card = lot("A", [(0, 100), (15, 110)], added=0)
        card.additions = [(at(10), 1)]  # a second copy at $100
        result = Performance([card]).attribution(at(0), at(20))
        # +$100 for the copy; then +$10 on each of the two.
        self.assertAlmostEqual(result["acquisitions"], 100)
        self.assertAlmostEqual(result["market_change"], 20)
        self.assertEqual(card.held(at(20)), 2)
        self.assertEqual(card.held(at(5)), 1)


class PriceChartingGradingPrices(unittest.TestCase):
    LINK = "https://www.pricecharting.com/game/pokemon-astral-radiance/hoothoot-tg12"

    def snapshots(self):
        return [
            {"grade": "PSA_10", "source": PRICE_GUIDE_SOURCE, "value": 410.0,
             "observed_at": at(1).isoformat(),
             "metadata": {"provider": "PriceCharting", "price_label": "PSA 10", "page_url": self.LINK}},
            {"grade": "PSA_10", "source": "eBay graded sold median (via TCGGO)", "value": 400.0,
             "observed_at": at(0).isoformat(), "metadata": {"provider": "TCGGO", "sample_size": 4}},
        ]

    def card(self, link):
        return {"id": "c1", "name": "Hoothoot", "variant": "Holofoil",
                "marketplace_urls": {"pricecharting_url": link} if link else {}}

    def test_linked_page_is_used_over_tcggo(self):
        values = build_market_values(self.snapshots(), self.card(self.LINK + "?q=hoothoot"))
        self.assertEqual(values["PSA_10"]["estimate"], 410.0)
        self.assertEqual(values["PSA_10"]["method"], "pricecharting_guide")

    def test_prices_from_a_removed_or_changed_link_are_ignored(self):
        for link in (None, "https://www.pricecharting.com/game/pokemon-x/other-1"):
            values = build_market_values(self.snapshots(), self.card(link))
            self.assertEqual(values["PSA_10"]["estimate"], 400.0)  # back to TCGGO

    def test_small_hits_are_left_out_unless_a_chase_rarity(self):
        def small(card_id, rarity):
            return {"id": card_id, "card": {"id": card_id, "name": card_id, "rarity": rarity},
                    "ownership_grade": "RAW", "quantity": 1, "small_hit": True, "market_values": {}}

        items = [small("common", "Common"), small("rare", "Rare"), small("none", None),
                 small("ir", "Illustration Rare"), small("sar", "Special Art Rare")]
        inputs = grading.inputs_from_collection(items)
        self.assertEqual([entry["card"]["id"] for entry in inputs], ["ir", "sar"])
        self.assertTrue(all(entry["small_hit"] for entry in inputs))


class GradingDataRefresh(unittest.IsolatedAsyncioTestCase):
    async def test_recent_sales_and_populations_for_each_raw_card(self):
        items = [
            {"id": "i1", "card_id": "a", "ownership_grade": "RAW"},
            {"id": "i2", "card_id": "a", "ownership_grade": "RAW"},
            {"id": "i3", "card_id": "b", "ownership_grade": "RAW"},
            {"id": "i4", "card_id": "small", "ownership_grade": "RAW", "small_hit": True},
            {"id": "i5", "card_id": "graded", "ownership_grade": "PSA_10"},
            {"id": "i6", "card_id": "ir", "ownership_grade": "RAW", "small_hit": True},
        ]
        cards = {card_id: {"id": card_id, "poketrace_id": f"pt-{card_id}"} for card_id in ("a", "b")}
        # Small hits only count when they're a chase rarity.
        cards["small"] = {"id": "small", "poketrace_id": "pt-small", "rarity": "Common"}
        cards["ir"] = {"id": "ir", "poketrace_id": "pt-ir", "rarity": "Illustration Rare"}
        searched, inserted, saved = [], [], {}
        stored = {"b": {"counts": [1] * 10, "fetched_at": datetime.now(timezone.utc).isoformat()}}

        async def fake_look_up(batch):
            searched.extend(card["id"] for card in batch)
            return {card["id"]: {
                "PSA_9": {"value": 55.0, "sales": 3, "used": 3, "last_sale": "2026-12-20"},
                "PSA_10": {"value": 600.0, "sales": 1, "used": 1, "last_sale": "2026-12-20"},
            } for card in batch}, None

        async def fake_population(poketrace_id):
            return {"counts": [0, 0, 0, 0, 2, 2, 3, 12, 43, 49], "total": 111, "gem_rate": 0.44}

        state = {price_sync.POPULATION_KEY: dict(stored)}

        with mock.patch.object(price_sync.db, "get_collection_items", lambda: items), \
             mock.patch.object(price_sync.db, "get_cards", lambda ids: {i: cards[i] for i in ids}), \
             mock.patch.object(price_sync.db, "insert_price_snapshots", lambda rows: inserted.extend(rows)), \
             mock.patch.object(price_sync.graded_sales, "look_up", fake_look_up), \
             mock.patch.object(price_sync.pokemonpricetracker, "configured", lambda: False), \
             mock.patch.object(price_sync.poketrace, "get_population", fake_population), \
             mock.patch.object(price_sync.state_store, "get", lambda key: state.get(key)), \
             mock.patch.object(price_sync.state_store, "set", lambda key, value: state.__setitem__(key, value)):
            record = price_sync._new_grading_record()
            await price_sync._pull_grading_data(record)
        saved = state[price_sync.POPULATION_KEY]

        self.assertEqual(searched, ["a", "b", "ir"])
        # PSA 10 had one sale: not enough to price.
        self.assertEqual([(row["card_id"], row["grade"], row["value"]) for row in inserted],
                         [("a", "PSA_9", 55.0), ("b", "PSA_9", 55.0), ("ir", "PSA_9", 55.0)])
        self.assertTrue(all(row["source"] == price_sync.GRADING_SALES_SOURCE for row in inserted))
        # b's population was read this week, so only a's and ir's are looked up.
        self.assertEqual(saved["a"]["counts"][-1], 49)
        self.assertEqual(saved["b"], stored["b"])
        self.assertNotIn("small", saved)
        self.assertEqual((record["updated"], record["populations"]), (3, 2))

        values = build_market_values([{**inserted[0], "observed_at": at(0).isoformat()}])
        self.assertEqual((values["PSA_9"]["estimate"], values["PSA_9"]["method"]), (55.0, "recent_sales"))

    async def test_populations_wait_when_poketrace_runs_low(self):
        async def limited(poketrace_id):
            raise price_sync.poketrace.PokeTraceRateLimited("2 left")

        record = price_sync._new_grading_record()
        with mock.patch.object(price_sync.poketrace, "get_population", limited), \
             mock.patch.object(price_sync.state_store, "get", lambda key: {}), \
             mock.patch.object(price_sync.state_store, "set", lambda key, value: None):
            await price_sync.refresh_populations([{"id": "a", "poketrace_id": "x"}], record)
        self.assertIn("1 PSA population reports wait", record["population_note"])

    async def run_grading(self, cards, state, tracker_prices=None):
        """`cards`: raw card ids; there's one graded card too. Returns the
        tracker and Card API lookups, saved rows and the record."""
        items = [{"id": f"i-{c}", "card_id": c, "ownership_grade": "RAW"} for c in cards]
        items.append({"id": "i-g", "card_id": "graded", "ownership_grade": "PSA_10"})
        catalog = {c: {"id": c, "tcgplayer_id": f"tcg-{c}"} for c in cards}
        tracked, searched, inserted = [], [], []
        stored = {price_sync.TRACKER_STATE_KEY: state}

        async def fake_tracker(batch, reserve):
            tracked.append((batch[0]["id"], reserve))
            return {batch[0]["id"]: (tracker_prices or {}).get(batch[0]["id"])}, None

        async def fake_card_api(batch):
            searched.extend(card["id"] for card in batch)
            return {card["id"]: None for card in batch}, None

        async def no_populations(cards, record):
            return None

        with mock.patch.object(price_sync.db, "get_collection_items", lambda: items), \
             mock.patch.object(price_sync.db, "get_cards", lambda ids: {i: catalog[i] for i in ids}), \
             mock.patch.object(price_sync.db, "insert_price_snapshots", lambda rows: inserted.extend(rows)), \
             mock.patch.object(price_sync.pokemonpricetracker, "configured", lambda: tracker_prices is not None), \
             mock.patch.object(price_sync.pokemonpricetracker, "look_up", fake_tracker), \
             mock.patch.object(price_sync.graded_sales, "look_up", fake_card_api), \
             mock.patch.object(price_sync, "refresh_populations", no_populations), \
             mock.patch.object(price_sync.state_store, "get", lambda key: stored.get(key)), \
             mock.patch.object(price_sync.state_store, "set", lambda key, value: stored.__setitem__(key, value)):
            record = price_sync._new_grading_record()
            await price_sync._pull_grading_data(record)
        return tracked, searched, inserted, record, stored[price_sync.TRACKER_STATE_KEY]

    async def test_pokemonpricetracker_does_the_oldest_checked_cards_first(self):
        now = price_sync._now()
        state = {
            "checked": {
                "a": {"at": (now - timedelta(days=1)).isoformat(), "grades": []},
                "c": {"at": (now - timedelta(days=5)).isoformat(), "grades": []},
            },
            "card_api_at": now.isoformat(),  # The Card API isn't due.
        }
        price = {"value": 24.95, "sales": 16, "used": 16, "last_sale": "2026-12-20",
                 "confidence": "high", "method": "14day_filtered_weighted"}

        with mock.patch.object(price_sync, "TRACKER_BATCH_SIZE", 2):
            tracked, searched, inserted, record, state = await self.run_grading(
                ["a", "b", "c"], state, tracker_prices={"b": {"PSA_9": price, "PSA_10": {**price, "value": 60.0}}}
            )

        # Never checked first, then the longest ago; the graded card's 2
        # credits (plus the reserve) are left for Refresh Graded Cards.
        reserve = 2 + price_sync.pokemonpricetracker.DAILY_RESERVE
        self.assertEqual(tracked, [("b", reserve), ("c", reserve)])
        self.assertEqual([(row["card_id"], row["grade"], row["value"]) for row in inserted],
                         [("b", "PSA_9", 24.95), ("b", "PSA_10", 60.0)])
        self.assertTrue(all(row["source"] == price_sync.TRACKER_GUIDE_SOURCE for row in inserted))
        self.assertEqual(state["checked"]["b"]["grades"], ["PSA_9", "PSA_10"])
        self.assertEqual(state["checked"]["c"]["grades"], [])
        self.assertEqual(searched, [])
        self.assertEqual((record["tracker_checked"], record["tracker_priced"], record["card_api_ran"]), (2, 1, False))

        values = build_market_values([{**inserted[0], "observed_at": at(0).isoformat()}])
        self.assertEqual((values["PSA_9"]["estimate"], values["PSA_9"]["method"]), (24.95, "tracker_recent_sales"))

    async def test_the_card_api_fills_in_what_pokemonpricetracker_hasnt_priced_lately(self):
        now = price_sync._now()
        recent, old = (now - timedelta(days=1)).isoformat(), (now - timedelta(days=10)).isoformat()
        state = {
            "checked": {
                "a": {"at": recent, "grades": ["PSA_9", "PSA_10"]},  # skipped
                "b": {"at": recent, "grades": ["PSA_10"]},           # no PSA 9
                "c": {"at": old, "grades": ["PSA_9", "PSA_10"]},     # too long ago
            },
            "card_api_at": (now - timedelta(days=4)).isoformat(),
        }
        _, searched, _, record, state = await self.run_grading(["a", "b", "c"], state)
        self.assertEqual(searched, ["b", "c"])
        self.assertTrue(record["card_api_ran"])
        self.assertGreater(state["card_api_at"], (now - timedelta(minutes=1)).isoformat())

        # Not due again for 3 days.
        _, searched, _, record, _ = await self.run_grading(["a", "b", "c"], state)
        self.assertEqual(searched, [])
        self.assertFalse(record["card_api_ran"])


class PsaOnlyGradedPrices(unittest.TestCase):
    def guide(self, grade, value, hours, provider="PriceCharting", label=None):
        return {
            "grade": grade, "value": value, "observed_at": at(hours).isoformat(),
            "source": {"PriceCharting": PRICE_GUIDE_SOURCE,
                       "The Card API": price_sync.GRADING_SALES_SOURCE,
                       "PokemonPriceTracker": price_sync.TRACKER_GUIDE_SOURCE}[provider],
            "metadata": {"provider": provider, "price_label": label or grade.replace("_", " ")},
        }

    def test_pricecharting_grade_9_never_prices_a_psa_9(self):
        values = build_market_values([
            self.guide("PSA_9", 47.0, 0, label="Grade 9"),
            self.guide("PSA_10", 400.0, 0, label="PSA 10"),
        ])
        self.assertIsNone(values["PSA_9"]["estimate"])
        [excluded] = [c for c in values["PSA_9"]["components"] if c["role"] == "excluded"]
        self.assertIn("every grading company", excluded["reason"])
        # Its PSA 10 is PSA only, so it still counts.
        self.assertEqual(values["PSA_10"]["estimate"], 400.0)

        # A PSA-only price is used instead.
        values = build_market_values([
            self.guide("PSA_9", 47.0, 1, label="Grade 9"),
            self.guide("PSA_9", 24.95, 0, provider="The Card API"),
        ])
        self.assertEqual(values["PSA_9"]["estimate"], 24.95)

    def test_pokemonpricetracker_is_preferred_until_it_goes_stale(self):
        tracker = self.guide("PSA_10", 403.0, 0, provider="PokemonPriceTracker")
        newer = self.guide("PSA_10", 475.0, 72, provider="The Card API")
        self.assertEqual(build_market_values([newer, tracker])["PSA_10"]["estimate"], 403.0)

        much_newer = self.guide("PSA_10", 475.0, 24 * 20, provider="The Card API")
        self.assertEqual(build_market_values([much_newer, tracker])["PSA_10"]["estimate"], 475.0)


class GradingChecker(unittest.TestCase):
    def test_any_card_is_checked_like_your_own_cards(self):
        card = {"id": "pt-1", "name": "Hoothoot", "card_number": "TG12/TG30", "set_name": "Astral Radiance"}
        sales = {"PSA_9": {"value": 55.0, "sales": 4, "used": 4, "last_sale": "2026-12-20"},
                 "PSA_10": {"value": 599.5, "sales": 6, "used": 6, "last_sale": "2026-12-21"}}
        population = {"counts": [0, 0, 0, 0, 2, 2, 3, 12, 43, 49], "total": 111}

        result = grading.check_card(card, 7.99, sales, population, grading_cost=30)
        self.assertEqual(result["psa10_net"], 561.51)
        self.assertEqual(result["psa9_net"], 17.01)
        self.assertEqual((result["gem_rate"], result["psa_graded"]), (44.1, 111))
        self.assertEqual(result["label"], "Excellent Opportunity")

    def test_populations_from_poketrace_come_first(self):
        items = [{"id": "a", "card": {"id": "c1", "name": "c1"}, "ownership_grade": "RAW",
                  "quantity": 1, "market_values": {}}]
        inputs = grading.inputs_from_collection(items, {}, {"c1": {"counts": [1] * 10}})
        self.assertEqual(inputs[0]["psa_population"], [1] * 10)


if __name__ == "__main__":
    unittest.main()
