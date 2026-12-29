"""Recent PSA sales for Pokémon cards (graded_sales), with real sale titles
from The Card API."""

import unittest

from app.services import graded_sales, poketrace


def sale(title, price=100.0, grader="PSA", grade="10", confirmed=True, day=20, sale_id=None):
    return {"id": sale_id or f"{title}-{price}-{day}", "title": title, "price": price,
            "price_confirmed": confirmed, "grader": grader, "grade": grade,
            "sale_date": f"2026-12-{day:02d}"}


GLACEON = {"id": "g", "name": "Glaceon GX (Secret Rare)", "card_number": "159/156",
           "set_name": "SM - Ultra Prism", "variant": "Holofoil"}
LUGIA = {"id": "l", "name": "Lugia", "card_number": "132/185",
         "set_name": "SWSH04: Vivid Voltage", "variant": "Reverse_Holofoil"}
YAMPER = {"id": "y", "name": "Yamper (Japanese)", "card_number": "086/080",
          "set_name": "M2: Inferno X", "variant": "Holofoil"}


class MatchingTests(unittest.TestCase):
    def test_the_card_number_must_match(self):
        self.assertTrue(graded_sales.matches(
            sale("Glaceon Gx 159/156 Secret Ultra Prism Pokemon PSA 10 Gem Mint *658"), GLACEON))
        self.assertTrue(graded_sales.matches(
            sale("2018 Pokemon Sun & Moon Ultra Prism Glaceon #159/156 PSA 9"), GLACEON))
        for title in (
            "2018 POKEMON SUN & MOON ULTRA PRISM #141 FULL ART/GLACEON GX PSA 10",
            "2019 Pokemon Sun & Moon Hidden Fates Shiny Glaceon GX #SV55 PSA 10 GEM MINT",
        ):
            self.assertFalse(graded_sales.matches(sale(title), GLACEON), title)

        holo_lugia = {**LUGIA, "variant": "Holofoil"}
        self.assertTrue(graded_sales.matches(
            sale("2020 POKEMON SWORD & SHIELD VIVID VOLTAGE #132 LUGIA-HOLO PSA 10"), holo_lugia))
        # 14/132 is card 14 of a 132-card set.
        self.assertFalse(graded_sales.matches(
            sale("Pokemon Lugia Reverse Holo Secret Wonders 14/132 PSA 9 Mint"), LUGIA))

    def test_variant_and_language_must_match(self):
        self.assertFalse(graded_sales.matches(
            sale("2020 POKEMON SWORD & SHIELD VIVID VOLTAGE #132 LUGIA-HOLO PSA 10"), LUGIA))
        self.assertTrue(graded_sales.matches(
            sale("Lugia 132/185 Reverse Holo Vivid Voltage PSA 9"), LUGIA))

        title = "2025 POKEMON JAPANESE M2-INFERNO X ART RARE #086 YAMPER PSA 9"
        self.assertTrue(graded_sales.matches(sale(title), YAMPER))
        english = {**YAMPER, "name": "Yamper"}
        self.assertFalse(graded_sales.matches(sale(title), english))
        self.assertFalse(graded_sales.matches(sale("Yamper 086/080 Inferno X PSA 10"), YAMPER))

    def test_only_psa_grades_with_a_confirmed_price(self):
        title = "Glaceon GX 159/156 Ultra Prism"
        records = [
            sale(f"{title} PSA 10", 400), sale(f"{title} PSA 10", 500),
            sale(f"{title} PSA 10", 900, confirmed=False),
            sale(f"{title} CGC 10", 300, grader="CGC"),
            sale(f"{title} PSA 9 OC", 50, grade="9"),
            sale(f"{title} Signed PSA/DNA PSA 10", 2000),
            sale(f"{title} PSA 9", 70, grade="9"),
        ]
        summary = graded_sales.summarize(records, GLACEON)
        self.assertEqual((summary["PSA_10"]["value"], summary["PSA_10"]["sales"]), (450.0, 2))
        self.assertEqual(summary["PSA_9"]["sales"], 1)
        self.assertNotIn("CGC_10", summary)
        self.assertIsNotNone(graded_sales.priced(summary, "PSA_10"))
        self.assertIsNone(graded_sales.priced(summary, "PSA_9"))
        self.assertIn("Only 1 PSA 9 sale", graded_sales.describe(summary, "PSA_9"))


class QueryTests(unittest.TestCase):
    def test_searches(self):
        # The Card API matches numbers as written, so both spellings.
        self.assertEqual(graded_sales.queries(YAMPER), ["yamper 086 psa", "yamper 86 psa"])
        self.assertEqual(graded_sales.queries(GLACEON), ["glaceon 159 psa"])
        self.assertEqual(
            graded_sales.queries({"name": "Hoothoot", "card_number": "TG12/TG30"}), ["hoothoot tg12 psa"])
        self.assertEqual(
            graded_sales.queries({"name": "Team Rocket's Wobbuffet (Japanese)", "card_number": "103/098"}),
            ["wobbuffet 103 psa"])
        self.assertEqual(
            graded_sales.queries({"name": "Origin Forme Dialga V (Alternate Full Art)", "card_number": "177/189"}),
            ["dialga 177 psa"])
        self.assertEqual(graded_sales.subject({"name": "Ho-Oh V"}), ["ho", "oh"])
        self.assertEqual(graded_sales.queries({"name": "Crystal Tower's Entei", "card_number": None}), [])


class PopulationTests(unittest.TestCase):
    def test_poketrace_population_by_grade(self):
        card = {"population": {"total": 1117, "gemRate": 0.444, "updatedAt": "2026-12-24T01:02:33Z",
                               "grades": [{"grade": "1", "count": 1}, {"grade": "1.5", "count": 2},
                                          {"grade": "9", "count": 374}, {"grade": "10", "count": 496}]}}
        population = poketrace.population_from(card)
        self.assertEqual(population["counts"], [1, 0, 0, 0, 0, 0, 0, 0, 374, 496])
        self.assertEqual((population["total"], population["gem_rate"]), (1117, 0.444))
        self.assertIsNone(poketrace.population_from({"population": {"total": 0}}))
        self.assertIsNone(poketrace.population_from({}))


if __name__ == "__main__":
    unittest.main()
