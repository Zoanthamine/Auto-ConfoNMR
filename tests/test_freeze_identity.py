"""T16/T17. Verify the published snapshot independently of the viewer."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
from unittest.mock import patch

import nmrflow
import project_console as pc
import project_render
from test_freeze_local import LocalCase, snapshot


class FrozenIdentityTests(LocalCase):
    def test_five_representations_and_native_paths(self):
        import local_project as local

        edits = dict(task_preset="full_evidence", solvent="pyridine", cap=8,
                     sampling_crest_quick=None, sampling_gfn2_max_frames=None)
        with patch.object(project_render, "preview_inputs", wraps=project_render.preview_inputs) as render:
            plan, frozen = self.create(edits=edits)
        stage = render.call_args.args[0]
        self.assertNotEqual(stage, self.project)
        path, cfg, ini = pc.sync(self.project, write=False)
        self.assertEqual(cfg, json.loads(path.read_bytes()))
        self.assertEqual({k: v for k, v in cfg.items() if k != "software"}, plan["config"])
        self.assertEqual(ini.getint("计算", "cores"), 4)
        self.assertEqual(ini["方案"]["sampling_solvation"], "none")
        self.assertIn("pyridine", (self.project / "计算方案.md").read_text(encoding="utf-8"))
        preview = self.project / "参数预览"
        self.assertIn("%maxcore 2000", (preview / "JHH_fast.inp").read_text(encoding="utf8"))
        self.assertIn("CPCM(pyridine)", (preview / "NMR_fast.inp").read_text(encoding="utf8"))
        self.assertEqual(frozen["root"], str(self.project))
        self.assertEqual(local.check(self.project, site=self.site)["plan_id"], plan["plan_id"])
        native = nmrflow.resolve_calculation_paths(cfg, self.project)
        self.assertEqual(native["output"], str(self.project / "过程文件"))
        self.assertEqual(native["candidates"][0]["input"], str(self.project / "inputs/A.sdf"))
        self.assertFalse(any(stage.name.encode() in b for b in snapshot(self.project).values()))

    def test_refuse_moved_project_site_or_tool_drift(self):
        import local_project as local
        self.create()
        moved = self.root / "moved"
        shutil.copytree(self.project, moved)
        with self.assertRaises(ValueError):
            local.check(moved, site=self.site)
        with self.assertRaises(ValueError):
            local.check(self.project, site=dict(self.site, work_root=str(moved)))
        Path(self.site["software"]["crest"]).write_bytes(b"changed tool")
        with self.assertRaisesRegex(ValueError, "crest"):
            local.check(self.project, site=self.site)

    def test_immutable_snapshot_rejects_changes_and_unexpected_dependencies(self):
        import local_project as local
        self.create()
        for name in ("inputs/A.sdf", "inputs/B.pdb", "workflow/nmrflow.py", "workflow/resources/isostat",
                     "workflow/unlisted.py", "workflow/resources/extra", "job.json", "project.ini",
                     "参数预览/NMR_acc.inp", "计算方案.md", "程序版本SHA256.json", "模块选择.json",
                     "plan.json", "local-freeze.json", "experiment.csv", "assignments.csv"):
            path = self.project / name
            old = path.read_bytes() if path.exists() else None
            path.write_bytes(b"changed")
            try:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    local.check(self.project, site=self.site)
            finally:
                if old is None:
                    path.unlink()
                else:
                    path.write_bytes(old)
        with self.assertRaises(ValueError):
            pc.sync(self.project)

    def test_notes_and_new_personal_defaults_do_not_rewrite_frozen_job(self):
        import local_project as local
        _, receipt = self.create()
        (self.project / "notes.txt").write_text("private")
        self.site["preferences"] = dict(cores_per_candidate=2)
        self.assertEqual(local.check(self.project, site=self.site), receipt)

    def test_program_drift_even_after_rewriting_the_project_manifest(self):
        import local_project as local
        from site_probes import fingerprint
        self.create()
        workflow = self.project / "workflow"
        (workflow / "nmrflow.py").write_text("raise AssertionError", encoding="ascii")
        pc.manifest(self.project, workflow)
        path = self.project / "local-freeze.json"
        receipt = json.loads(path.read_bytes())
        del receipt["freeze_id"]
        receipt["files"] = local._inventory(self.project)
        receipt["freeze_id"] = fingerprint(receipt)
        path.write_text(json.dumps(receipt), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "workflow"):
            local.check(self.project, site=self.site)

    def test_frozen_helper_must_remain_executable_on_the_project_volume(self):
        import local_project as local
        self.create()
        helper = self.project / "workflow/resources/isostat"
        if os.name == "nt":
            access = os.access

            def deny_helper(path, mode):
                return False if Path(path) == helper and mode == os.X_OK else access(path, mode)

            self.enterContext(patch("os.access", side_effect=deny_helper))
        else:
            helper.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "isostat"):
            local.check(self.project, site=self.site)

    def test_output_must_be_absent_or_a_real_project_directory(self):
        import local_project as local
        self.create()
        output = self.project / "过程文件"
        output.write_text("occupied")
        with self.assertRaises(ValueError):
            local.check(self.project, site=self.site)
        output.unlink()
        if os.name != "nt":
            output.symlink_to(self.root, target_is_directory=True)
            with self.assertRaises(ValueError):
                local.check(self.project, site=self.site)
            output.unlink()
        output.mkdir()
        local.check(self.project, site=self.site)

    def test_local_publication_is_exclusive(self):
        import local_project as local
        plan = local.preview(self.files, **self.facts)

        def attempt(_):
            try:
                local.create(self.project, self.files, plan_id=plan["plan_id"], **self.facts)
                return "published"
            except FileExistsError:
                return "exists"

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(attempt, range(2))), ["published", "exists"])
        self.assertEqual(local.check(self.project, site=self.site)["plan_id"], plan["plan_id"])
        self.assertFalse(list(self.root.glob(".freeze-*")))

    def test_local_failure_never_publishes(self):
        with patch.object(project_render, "preview_inputs", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.create()
        self.assertFalse(self.project.exists())
        self.assertFalse(list(self.root.glob(".freeze-*")))
