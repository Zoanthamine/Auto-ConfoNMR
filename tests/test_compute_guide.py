"""Two offline exercises for docs/compute-core-guide.zh-CN.md."""
import inspect
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import nmrflow
import postprocess
import shift_statistics
from managed_reports import publish_local
from test_recovery_flow import FlowCase


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


class StatisticsLesson(unittest.TestCase):
    def test_shared_dp4plus_and_missing_signal(self):
        self.assertIs(postprocess.dp4plus, shift_statistics.dp4plus)
        self.assertEqual(Path(inspect.getsourcefile(postprocess.dp4plus)).name, "shift_statistics.py")

        # Synthetic parameters for a symmetry check only.
        params = {"TMS": {"C": 200.0}, "unscaled": {"C_sp3": (0.0, 1.0, 5)},
                  "scaled": {"C": (1.0, 5)}}
        rows = [dict(nucleus="C", experimental_ppm=x, shielding=200.0 - x, hybridization="sp3")
                for x in (10.0, 25.0, 60.0)]
        result = postprocess.dp4plus({"A": rows, "B": rows.copy()}, params)
        scores = result["probabilities_percent"]["all_combined"]
        self.assertAlmostEqual(scores["A"], 50.0)
        self.assertAlmostEqual(scores["B"], 50.0)

        incomplete = shift_statistics.dp4plus({"A": rows, "B": rows[:2]}, params)
        self.assertEqual(incomplete["nuclei"]["C"]["status"], "insufficient_signals")
        self.assertEqual(incomplete["probabilities_percent"], {})


class ReceiptLesson(FlowCase):
    def test_quick_candidates_through_publication_and_missing_receipt(self):
        # Observe the real result returned to the admitted worker. FlowCase supplies fake tools.
        batches = []
        execute = nmrflow.execute

        def observe(*args, **kwargs):
            batch = execute(*args, **kwargs)
            batches.append(batch)
            return batch

        with patch.object(nmrflow, "execute", side_effect=observe):
            for cid in self.members:
                self.execute(cid)
        self.assertEqual(len(batches), len(self.members))
        for cid, batch in zip(self.members, batches):
            self.assertIsInstance(batch, tuple)
            result, = batch
            folder = self.output / cid
            self.assertEqual(result.candidate, cid)
            self.assertEqual(result.state, folder / "state.json")
            state = read(result.state)
            self.assertEqual(state["status"], "complete")
            self.assertEqual(state["conformers_sha256"], result.conformers_sha256)
            self.assertEqual(nmrflow.digest(folder / "conformers.json"), result.conformers_sha256)
            ensemble = read(folder / "conformers.json")
            self.assertEqual(ensemble["weight_model"], "gfn2_electronic_energy")
            self.assertAlmostEqual(sum(row["weight"] for row in ensemble["records"]), 1.0)
            self.assertEqual(ensemble["nmr_ids"], [])
            receipt = read(folder / "sampling/receipt.json")
            self.assertEqual(receipt["source_sha256"], nmrflow.digest(self.project / f"inputs/{cid}.sdf"))
            self.assertEqual(receipt["output_sha256"], nmrflow.digest(folder / "sampling/gfn2.xyz"))

        calls = self.calls.copy()
        self.assertEqual(self.assess()["verified"], list(self.members))
        publish_local(self.ledger, self.run_id, site=self.site)
        pointer = self.project / "results/latest.json"
        previous = pointer.read_bytes()
        latest = read(pointer)
        version = self.project / "results" / latest["version"]
        manifest = read(version / "manifest.json")
        self.assertEqual(nmrflow.digest(version / "manifest.json"), latest["manifest_sha256"])
        self.assertEqual(manifest["version"], latest["version"])
        for cid in self.members:
            name = f"single/module_exports/conformers/{cid}/populations.csv"
            self.assertIn(name, manifest["attachments"].values())
            self.assertEqual(nmrflow.digest(version / name), manifest["files"][name]["sha256"])

        # Only damage the disposable project created by FlowCase.
        (self.output / "B/sampling/receipt.json").unlink()
        self.assertTrue(nmrflow.candidate_complete(self.output / "B"))
        with self.assertRaises(ValueError):
            publish_local(self.ledger, self.run_id, site=self.site)
        self.assertEqual(pointer.read_bytes(), previous)
        self.assertEqual(self.calls, calls)
