"""T44 dry boundary only. Stop before optimization. No real tools or fake completion."""
import json
import os
from unittest.mock import Mock, patch

import ledger_project
import nmrflow
from portable_archive import read_zip
from ensemble_cases import bundle
from approved_worker import run_frozen
from test_freeze_local import LocalCase


class BeforeOptimization(Exception):
    pass


class FixedInputs(LocalCase):
    def setUp(self):
        native = nmrflow.run_candidate
        super().setUp()
        raw, self.source = bundle()
        self.files = read_zip(raw)
        self.plan, self.receipt = self.create(ensemble=self.source,
                                              edits=dict(cap=8, gfn2_energy_window_kcal=5.0))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(nmrflow, "run_candidate", native))
        self.sampling = self.enterContext(patch("sampling.sample", side_effect=AssertionError("resampling")))
        self.openconf = self.enterContext(patch("sampling.openconf_candidates", side_effect=AssertionError()))
        self.orca = self.enterContext(patch("nmrflow.orca_opt_freq", side_effect=BeforeOptimization))
        self.event = Mock()

    def enter(self, candidate):
        run_frozen(self.project / "job.json", candidate, self.event,
                              freeze_id=self.receipt["freeze_id"])

    def test_native_selection_reaches_refinement_without_sampling(self):
        selected = []
        original = nmrflow.select_ensemble
        def capture(*args):
            result = original(*args)
            selected.append([index for index, _, _ in result])
            return result
        with patch("nmrflow.select_ensemble", side_effect=capture):
            for cid in "AB":
                with self.assertRaises(BeforeOptimization):
                    self.enter(cid)
                run = self.project / "过程文件" / cid
                meta = json.loads((run / "sampling/sampling.json").read_bytes())
                self.assertEqual((meta["protocol"], meta["input_frame_count"]), ("external_xyz", 8))
                identity = json.loads((run / "state.json").read_bytes())["identity"]
                self.assertEqual(identity["sdf_sha256"], self.receipt["files"][f"inputs/{cid}.sdf"])
                self.assertFalse((run / "sampling/receipt.json").exists())
                self.assertFalse((run / "conformers.json").exists())
        self.assertEqual(selected, [list(range(1, 9))] * 2)
        self.assertEqual(self.orca.call_count, 2)
        self.sampling.assert_not_called()
        self.openconf.assert_not_called()
        self.event.assert_not_called()

    def test_worker_rejects_changed_sources_and_existing_completion(self):
        for name in ("inputs/A.sdf", "inputs/A.xyz", "inputs/ensemble.json"):
            path = self.project / name
            content = path.read_bytes()
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Changed frozen file"):
                path.write_bytes(content + b"\n")
                self.enter("A")
            path.write_bytes(content)
        run = self.project / "过程文件/A"
        run.mkdir(parents=True)
        state = run / "state.json"
        state.write_bytes(b'{"status":"complete"}')
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.enter("A")
        self.assertEqual(state.read_bytes(), b'{"status":"complete"}')
        self.orca.assert_not_called()
        self.sampling.assert_not_called()

    def test_late_ensemble_or_reference_change_prevents_the_next_driver(self):
        for cid, name in (("A", "inputs/A.sdf"), ("B", "inputs/ensemble.json")):
            path = self.project / name
            original = path.read_bytes()

            def mutate(candidate, cfg, run, project):
                path.write_bytes(original + b" ")
                nmrflow.command([self.site["software"]["orca"]], run, run / "late.log")

            with (self.subTest(name=name), patch.object(nmrflow, "run_candidate", mutate),
                  self.assertRaisesRegex(ValueError, "Changed frozen file")):
                self.enter(cid)
            path.write_bytes(original)
        self.event.assert_not_called()

    def test_ledger_snapshot_marks_sampler_free_execution(self):
        record = ledger_project.verified_project(self.project, site=self.site, freeze_id=self.receipt["freeze_id"])
        self.assertIs(record["sampling"], False)
