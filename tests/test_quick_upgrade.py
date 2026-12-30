"""A selected project supplies evidence only. It cannot grant a new calculation."""
from unittest.mock import patch

from test_studio_delivery import DeliveryFixture
import quick_upgrade
import verified_ensemble


class Upgrade(DeliveryFixture):
    def test_preview_consent_change_and_full_ensemble(self):
        self.admit()
        self.complete()
        job = self.project / "job.json"
        state = self.state / "converted"
        with patch("sampling.sample", side_effect=AssertionError("repeated sampling")):
            source, freeze = quick_upgrade.read(job)
            self.assertEqual(freeze, self.plan_freeze)
            self.assertFalse(state.exists())
            self.assertEqual([r["id"] for r in verified_ensemble._parse(source)["candidates"]], ["A", "B"])
            state.mkdir(mode=0o700)
            for name in ("local-freeze.json", "job.json", "过程文件/A/state.json",
                         "过程文件/A/sampling/receipt.json", "过程文件/B/sampling/atom_map.json",
                         "过程文件/B/sampling/gfn2.xyz", "inputs/B.sdf"):
                with self.subTest(name=name):
                    path = self.project / name
                    raw = path.read_bytes()
                    try:
                        path.write_bytes(raw[:len(raw)//2])
                        with self.assertRaises(ValueError):
                            quick_upgrade.register(job, source, freeze, state)
                        self.assertEqual(list(state.iterdir()), [])
                    finally:
                        path.write_bytes(raw)
            dest = quick_upgrade.register(job, source, freeze, state)
            self.assertEqual(verified_ensemble.load(dest, source["sha256"]), source)
            self.assertEqual(quick_upgrade.register(job, source, freeze, state), dest)
        self.assertEqual(self.before, self.counts())
