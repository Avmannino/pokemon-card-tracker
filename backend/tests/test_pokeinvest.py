"""PokeInvest's PSA 9 / PSA 10 prices for Grading Opportunities' gaps."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from app.services import grading, pokeinvest, price_sync

# Shaped like PokeInvest's documented /api/prices response.
RESPONSE = {
    "pokeinvest_id": "pi_12081",
    "page_url": "https://www.pokeinvest.io/card/evolving-skies/umbreon-vmax-215",
    "graded": [
        {"grader": "PSA", "grade": "10", "median_usd": 3237.49, "sales": 38, "window_days": 14,
         "newest_sale": {"date": "2026-12-15", "usd": 3100.0}},
        {"grader": "PSA", "grade": "9", "median_usd": 1825.0, "sales": 15, "window_days": 14,
         "newest_sale": {"date": "2026-12-13", "usd": 1680.0}},
        {"grader": "CGC", "grade": "10", "median_usd": 2428.0, "sales": 11, "window_days": 90},
        {"grader": "PSA", "grade": "8", "median_usd": 900.0, "sales": 4, "window_days": 30},
    ],
}


class PricesTests(unittest.TestCase):
    def test_psa_9_and_10_only(self):
        prices = pokeinvest.prices_from(RESPONSE)
        self.assertEqual(prices["PSA_10"]["value"], 3237.49)
        self.assertEqual((prices["PSA_9"]["sales"], prices["PSA_9"]["window_days"]), (15, 14))
        self.assertEqual(set(prices), {"PSA_9", "PSA_10", "page_url"})

    def test_one_sale_isnt_a_price(self):
        one = {"graded": [{"grader": "PSA", "grade": "10", "median_usd": 50.0, "sales": 1}]}
        self.assertNotIn("PSA_10", pokeinvest.prices_from(one))

    def test_printings_it_cant_tell_apart_are_skipped(self):
        self.assertTrue(pokeinvest.can_look_up({"tcgplayer_id": "1", "variant": "Holofoil"}))
        self.assertFalse(pokeinvest.can_look_up({"tcgplayer_id": "1", "variant": "Reverse_Holofoil"}))
        self.assertFalse(pokeinvest.can_look_up({"tcgplayer_id": "1", "variant": "1st_Edition_Holofoil"}))
        self.assertFalse(pokeinvest.can_look_up({"variant": "Holofoil"}))


class GapTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_cards_missing_a_psa_price_are_looked_up(self):
        now = datetime.now(timezone.utc)
        priced_row = lambda card_id, grade: {
            "card_id": card_id, "grade": grade, "source": price_sync.GRADING_SALES_SOURCE, "value": 50.0,
            "observed_at": now.isoformat(), "metadata": {"provider": "The Card API", "sale_count": 5},
        }
        cards = [
            {"id": "both", "tcgplayer_id": "1", "variant": "Holofoil"},
            {"id": "no9", "tcgplayer_id": "2", "variant": "Holofoil"},
            {"id": "reverse", "tcgplayer_id": "3", "variant": "Reverse_Holofoil"},
            {"id": "asked", "tcgplayer_id": "4", "variant": "Holofoil"},
        ]
        history = {"both": [priced_row("both", "PSA_9"), priced_row("both", "PSA_10")],
                   "no9": [priced_row("no9", "PSA_10")]}
        state = {"pokeinvest": {"asked": (now - timedelta(days=2)).isoformat()}}
        looked_up, rows = [], []

        async def fake_look_up(card):
            looked_up.append(card["id"])
            return pokeinvest.prices_from(RESPONSE)

        record = price_sync._new_grading_record()
        with mock.patch.object(price_sync.pokeinvest, "configured", lambda: True), \
             mock.patch.object(price_sync.pokeinvest, "look_up", fake_look_up), \
             mock.patch.object(price_sync.db, "get_price_snapshots_for_cards",
                               lambda ids: {i: history.get(i, []) for i in ids}):
            await price_sync._pull_pokeinvest_gaps(cards, state, rows, record)

        self.assertEqual(looked_up, ["no9"])
        self.assertEqual(sorted(row["grade"] for row in rows), ["PSA_10", "PSA_9"])
        self.assertTrue(all(row["metadata"]["provider"] == "PokeInvest" for row in rows))
        self.assertEqual(rows[0]["source_url"], RESPONSE["page_url"])
        self.assertEqual((record["pokeinvest_checked"], record["pokeinvest_priced"]), (1, 1))
        self.assertIn("no9", state["pokeinvest"])

    async def test_stops_when_the_months_calls_run_out(self):
        async def out(card):
            raise pokeinvest.OutOfCalls("used up")

        record = price_sync._new_grading_record()
        with mock.patch.object(price_sync.pokeinvest, "configured", lambda: True), \
             mock.patch.object(price_sync.pokeinvest, "look_up", out), \
             mock.patch.object(price_sync.db, "get_price_snapshots_for_cards", lambda ids: {}):
            await price_sync._pull_pokeinvest_gaps([{"id": "a", "tcgplayer_id": "1"}], {}, [], record)
        self.assertEqual(record["pokeinvest_note"], "used up")


class CheckerTests(unittest.TestCase):
    def test_pokeinvest_fills_a_grade_and_is_credited(self):
        card = {"id": "pt-1", "name": "Umbreon VMAX", "card_number": "215/203"}
        sales = {"PSA_10": {"value": 3000.0, "sales": 6, "used": 6, "last_sale": "2026-12-20"}}
        result = grading.check_card(card, 1700.0, sales, None, 30, pokeinvest.prices_from(RESPONSE))
        self.assertEqual((result["psa10_value"], result["psa9_value"]), (3000.0, 1825.0))
        self.assertEqual(result["credits"], ["PokeInvest"])


if __name__ == "__main__":
    unittest.main()
