"""The in-memory price history (db.get_price_snapshots_for_cards) stays the
same as reading the price_changes view again."""

import random
import unittest
from unittest import mock

from app import db


def price(row_id, value, day=None, source="TCGPlayer", grade="RAW", card_id="c1"):
    return {
        "id": row_id, "card_id": card_id, "grade": grade, "source": source, "value": value,
        "observed_at": f"2026-11-{day if day is not None else row_id:02d}T00:00:00+00:00",
    }


def price_changes(rows):
    """What the price_changes view returns for one card."""
    rows = sorted(rows, key=lambda row: (row["observed_at"], row["id"]))
    series = {}
    for row in rows:
        series.setdefault((row["grade"], row["source"]), []).append(row)
    kept = {
        row["id"]
        for group in series.values()
        for index, row in enumerate(group)
        if index == 0 or group[index - 1]["value"] != row["value"] or index == len(group) - 1
    }
    return [row for row in rows if row["id"] in kept]


class MergePricesTests(unittest.TestCase):
    def test_matches_the_view(self):
        rng = random.Random(1)
        for _ in range(200):
            rows = [
                price(n, rng.choice([1.0, 2.0]), source=rng.choice("ab"), grade=rng.choice(["RAW", "PSA_9"]))
                for n in range(1, 21)
            ]
            split = rng.randint(0, 20)
            merged = db.merge_prices(price_changes(rows[:split]), rows[split:])
            self.assertEqual(merged, price_changes(rows))

    def test_an_earlier_price_needs_a_reload(self):
        self.assertIsNone(db.merge_prices([price(1, 1.0, day=5)], [price(2, 2.0, day=3)]))

    def test_rows_already_there_are_ignored(self):
        history = [price(1, 1.0), price(2, 2.0)]
        self.assertEqual(db.merge_prices(history, [price(2, 2.0)]), history)


class HistoryCacheTests(unittest.TestCase):
    def test_only_new_prices_are_read(self):
        first, new, other = price(1, 1.0), price(2, 2.0), price(3, 9.0, card_id="c2")
        with mock.patch.multiple(db, _history={"c1": [first]}, _history_last_id=1), \
             mock.patch.object(db, "_fetch_all", return_value=[new, other]) as fetch, \
             mock.patch.object(db, "_read_history", side_effect=lambda ids: {i: [] for i in ids}) as read:
            before = db._history["c1"]
            self.assertEqual(db.get_price_snapshots_for_cards(["c1"]), {"c1": [first, new]})
            self.assertEqual(before, [first])  # replaced, never changed
            self.assertEqual(db._history_last_id, 3)
            self.assertEqual(fetch.call_count, 1)
            self.assertTrue(all(call.args[0] == [] for call in read.call_args_list))


if __name__ == "__main__":
    unittest.main()
