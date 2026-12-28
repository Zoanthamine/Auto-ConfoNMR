"""T26. Conservation tests use variable sets, not a particular molecule's counts."""
import unittest


class AccountingTests(unittest.TestCase):
    def example(self):
        return dict(ensemble=["a", "b", "c", "d", "e", "f", "g", "h"],
                    window=["a", "b", "c", "d", "e", "f", "g"],
                    selected=["b", "c", "d", "e", "f", "g"],
                    optimized=["b", "c", "e", "f", "g"], unique=["b", "e", "f", "g"],
                    frequency=["b", "e", "g"],
                    records=[dict(id="b", weight=.7, nmr_weight=1.), dict(id="g", weight=.3)],
                    chosen=["b"], covered=.7)

    def test_every_loss_has_its_own_denominator(self):
        from candidate_accounting import trace
        report = trace(**self.example())
        self.assertEqual([v["entering"] for v in report["stages"].values()], [8, 7, 6, 5, 4, 3, 2])
        self.assertEqual([v["excluded"] for v in report["stages"].values()],
                         [["h"], ["a"], ["d"], ["c"], ["f"], ["e"], ["g"]])
        self.assertEqual(report["selected_population"], .7)
        self.assertEqual(report["weight_sum"], 1.)
        self.assertEqual(report["selected_weight_sum"], 1.)

    def test_reordering_does_not_exclude_anything(self):
        from candidate_accounting import trace
        data = self.example()
        data["window"] = list(reversed(data["ensemble"]))
        data["selected"] = data["window"]
        report = trace(**data)
        self.assertEqual(report["stages"]["energy_window"]["excluded"], [])
        self.assertEqual(report["stages"]["selection"]["excluded"], [])

    def test_reintroduction_and_duplicate_ids_rejected(self):
        from candidate_accounting import trace
        for changes in (dict(selected=["h"]), dict(optimized=["b", "b"]), dict(unique=["b", "d"]),
                        dict(chosen=["b", "e"]), dict(chosen=[]), dict(frequency=["g"])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                trace(**dict(self.example(), **changes))

    def test_bad_weight_or_denominator_rejected(self):
        from candidate_accounting import trace
        for key, value in (("weight", -1), ("weight", .70000002), ("nmr_weight", float("inf")),
                           ("nmr_weight", .7), ("nmr_weight", True)):
            data = self.example()
            data["records"][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                trace(**data)
        with self.assertRaises(ValueError):
            trace(**dict(self.example(), covered=1.0))
