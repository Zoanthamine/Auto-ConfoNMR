"""A03. Exercise configuration equivalence and the actual report pointer."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import nmrflow
import workflow_lock as gates
import project_console as cli
import project_config_reader as reader
import report_publication as reports
from test_freeze_local import LocalCase, snapshot
from test_gaussian_disabled import make_project


def tree(root):
    return {p: (p.stat().st_mtime_ns, None if p.is_dir() else p.read_bytes())
            for p in root.rglob("*")}


class ProjectReaderTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        with redirect_stdout(io.StringIO()):
            self.project, self.cfg, *_ = make_project(root)
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("external process")))
        self.enterContext(patch.object(cli, "queue_guard", side_effect=AssertionError("scheduler")))

    def test_legacy_ini_experiment_and_append_proposals_are_read_only(self):
        p = self.project
        old = p / "项目配置.ini"
        (p / "project.ini").rename(old)
        with patch.object(gates, "output_lock", side_effect=AssertionError("lock")):
            for payload in (b"synthetic\n", b"replacement\n"):
                (p / "experiment.csv").write_bytes(payload)
                before = tree(p)
                current = reader.read_project(p, rules=nmrflow.project_rules())
                self.assertEqual(current, cli.sync(p, False))
                self.assertEqual(current[0], p / "job.json")
                with self.assertRaisesRegex(ValueError, "仅检查模式"):
                    cli.sync(p, False, append_methods=("NMR_ctrl",))
                self.assertEqual(tree(p), before)
        old.write_text("[bad]\n", encoding="utf8")
        before = tree(p)
        for method in (reports.project_reader(), lambda project: cli.sync(project, False)):
            with self.assertRaisesRegex(ValueError, "配置的节名"):
                method(p)
        self.assertEqual(tree(p), before)

    def test_missing_or_reindexed_reader_blocks_publication(self):
        p = self.project
        module = p / "workflow/project_config_reader.py"
        module.unlink()
        with self.assertRaisesRegex(ValueError, "project_config_reader"):
            reports.publish_pbs(p, self.cfg, prediction=True)
        module.write_bytes(b"modified")
        cli.manifest(p, p / "workflow")
        with self.assertRaisesRegex(ValueError, "project_config_reader"):
            reports.publish_pbs(p, self.cfg, prediction=True)
        self.assertFalse((p / "results/latest.json").exists())

    def test_changing_ini_after_render_cannot_replace_previous_report(self):
        p = self.project
        with patch.object(cli, "sync", side_effect=AssertionError("console callback")):
            reports.publish_pbs(p, self.cfg, prediction=True)
            pointer = p / "results/latest.json"
            previous = pointer.read_bytes()
            render = reports._render
            def edit(*args):
                result = render(*args)
                ini = p / "project.ini"
                ini.write_text(ini.read_text("utf8").replace("experiment = experiment.csv",
                                                            "experiment = other.csv"), encoding="utf8")
                return result
            with patch.object(reports, "_render", edit), self.assertRaisesRegex(ValueError, "settings changed"):
                reports.publish_pbs(p, self.cfg)
            self.assertEqual(pointer.read_bytes(), previous)


class OldFreezeTests(LocalCase):
    def test_reopen_with_a_different_installation_cannot_adopt_or_repair(self):
        import local_project
        plan, receipt = self.create()
        before = snapshot(self.project)
        path = self.root / "next-install"
        path.mkdir()
        with patch.object(local_project, "ROOT", path):
            self.assertEqual(reader.read_project(self.project, rules=nmrflow.project_rules())[1],
                             json.loads(before["job.json"]))
            with self.assertRaises(ValueError):
                local_project.check(self.project, site=self.site)
        self.assertEqual(snapshot(self.project), before)
        self.assertEqual(receipt["plan_id"], plan["plan_id"])
        self.assertEqual(receipt["freeze_id"], json.loads(before["local-freeze.json"])["freeze_id"])
