"""T25. Optional sampling evidence has to explain exactly which pools contributed."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import nmrflow as v5
import sampling
from managed_host_case import fixed_tool
from approved_worker import run_frozen
from test_freeze_local import LocalCase, snapshot
from test_recovery_evidence import inspect


class OpenConfTests(LocalCase):
    def setUp(self):
        self.runner = v5.run_candidate
        super().setUp()
        self.folder = self.project / "过程文件/A/sampling"
        self.report = self.folder / "openconf_report.json"
        self.summary = self.folder / "sampling.json"

    def calculate(self, mode):
        quick = dict(task_preset="conformers_only", modules=dict(conformer_weight="gfn2_energy"),
                     openconf_enabled=mode != "disabled")
        _, receipt = self.create(edits=quick)
        job = self.project / "job.json"
        module = SimpleNamespace(generate_conformers=None, preset_config=None)

        def generate(work, args):
            if mode == "fallback_to_crest":
                return subprocess.CompletedProcess(args, 1, stderr="fixture generation failure")
            _, geom = v5.xyz_read(work / "input.xyz")[0]
            Path(args[1]).write_text(v5.xyz_text(geom, "source=OpenConf conf_id=7"))
            return subprocess.CompletedProcess(args, 0)

        def tool(argv, *, cwd, **options):
            if mode == "mdopt_fallback_to_crest" and Path(cwd).name == "gfn2_openconf":
                return subprocess.CompletedProcess(argv, 1)
            return fixed_tool(argv, cwd=cwd, **options)

        # Exercise the native OpenConf branch, including its exception paths.
        # Replace only the generator and external chemistry programs.
        with (patch.object(v5, "run_candidate", self.runner), patch.dict(os.environ, {}, clear=True),
              patch.dict(sys.modules, openconf=module),
              patch.object(sys, "argv", ["test", "run", str(job), "--candidate", "A"]),
              patch.object(sampling, "_run_openconf", side_effect=generate),
              patch("subprocess.run", side_effect=tool)):
            run_frozen(job, "A", lambda *a, **k: None, freeze_id=receipt["freeze_id"])
        data = json.loads(self.summary.read_bytes())
        self.assertEqual(data["source_summary"]["openconf"]["status"], mode)
        before = snapshot(self.folder)
        self.assertEqual(inspect(self.project)["records"], 1)
        self.assertEqual(snapshot(self.folder), before)
        return data

    def test_disabled_has_no_report_or_candidates(self):
        self.calculate("disabled")
        self.assertFalse(self.report.exists())
        self.report.write_text("{}")
        with self.assertRaises(ValueError):
            inspect(self.project)

    def test_configured_generator_cannot_silently_disappear(self):
        data = self.calculate("fallback_to_crest")
        self.report.unlink()
        data["source_summary"]["openconf"] = dict(enabled=False, status="disabled", generated=0, accepted=0)
        v5.save(self.summary, data)
        with self.assertRaises(ValueError):
            inspect(self.project)

    def test_generation_failure_requires_the_warning_and_matching_report(self):
        data = self.calculate("fallback_to_crest")
        report = data["source_summary"]["openconf"]
        report["warning"] = None
        v5.save(self.summary, data)
        v5.save(self.report, report)
        with self.assertRaises(ValueError):
            inspect(self.project)

    def test_element_skip_requires_an_unclassifiable_element(self):
        with patch.object(sampling, "FREE_SASA_ELEMENTS", sampling.FREE_SASA_ELEMENTS - {"C"}):
            self.calculate("skipped_unclassifiable_elements")
        with self.assertRaises(ValueError):
            inspect(self.project)

    def test_failed_refinement_keeps_candidates_but_contributes_no_frames(self):
        data = self.calculate("mdopt_fallback_to_crest")
        self.assertNotIn("OpenConf", data["source_summary"]["initial_pool_sources"])
        self.assertTrue((self.folder / "openconf_candidates.xyz").is_file())
        data["openconf_mdopt_fallback"] = False
        v5.save(self.summary, data)
        with self.assertRaises(ValueError):
            inspect(self.project)

    def test_success_counts_and_settings_must_be_consistent_even_in_both_files(self):
        original = self.calculate("ok")
        self.assertEqual(original["source_summary"]["initial_pool_sources"]["OpenConf"], 1)
        for change in (dict(accepted=0), dict(generated=2), dict(rejected=True), dict(random_seed=123),
                       dict(status="fallback_to_crest", warning="stale")):
            data = json.loads(json.dumps(original))
            report = data["source_summary"]["openconf"]
            report.update(change)
            v5.save(self.summary, data)
            v5.save(self.report, report)
            with self.subTest(change=change), self.assertRaises(ValueError):
                inspect(self.project)

    def test_success_needs_independent_report_and_exact_refinement_input(self):
        self.calculate("ok")
        for path in (self.report, self.folder / "openconf_candidates.xyz"):
            raw = path.read_bytes()
            path.unlink()
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                inspect(self.project)
            path.write_bytes(raw)
        path.write_text(path.read_text().replace("conf_id=7", "conf_id=8"))
        with self.assertRaises(ValueError):
            inspect(self.project)
