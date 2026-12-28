"""T15. Trusted site choices and PBS are separate from the imported Studio data."""
import copy
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import nmrflow
import project_console as pc
from portable_archive import read_zip
from site_probes import fingerprint
from studio_cases import case_zip
from test_plan_budget import LIMITS, REQUEST


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class LocalCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = self.root / "local job"
        self.files = read_zip(case_zip("merged"))
        software = {}
        for name in ("crest", "obabel", "isostat", "orca", "shermo"):
            path = self.root / (name + ".exe")
            path.write_bytes(b"fixture only")
            path.chmod(0o755)
            software[name] = str(path)
        mpi = self.root / "mpi" / "bin"
        mpi.mkdir(parents=True)
        (mpi / "mpirun").write_bytes(b"fixture")
        (mpi / "mpirun").chmod(0o755)
        software["openmpi"] = str(mpi.parent)
        self.site = dict(schema_version=1, id="offline", kind="local", python=sys.executable,
                         work_root=str(self.root), software=software)
        self.facts = dict(site=self.site, limits=LIMITS, request=REQUEST)
        self.probe = self.enterContext(patch("site_doctor.diagnose", side_effect=self.diagnose))
        self.enterContext(patch.object(pc, "load_site", side_effect=AssertionError("PBS site")))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("external call")))
        self.enterContext(patch.object(nmrflow, "run_candidate", side_effect=AssertionError("calculation")))

    @staticmethod
    def diagnose(site, task, **kwargs):
        return dict(status="unverified", fingerprint=fingerprint([site, task, kwargs]), items={})

    def create(self, **options):
        import local_project as local
        facts = dict(self.facts, **options)
        plan = local.preview(self.files, **facts)
        receipt = local.create(self.project, self.files, plan_id=plan["plan_id"], accept_changes=True,
                               accept_concurrency=True, **facts)
        return plan, receipt


class BackendTests(LocalCase):
    def test_local_never_reads_cluster_or_queue(self):
        import local_project as local

        with patch.dict(os.environ, {}, clear=True):
            plan, receipt = self.create()
            before = snapshot(self.project)
            self.assertEqual(local.check(self.project, site=self.site), receipt)
            self.assertEqual(snapshot(self.project), before)
        self.assertEqual(receipt["plan_id"], plan["plan_id"])
        self.assertEqual(receipt["backend"], "local")
        self.assertEqual(receipt["status"], "unverified")
        self.assertNotIn("allow_local_compute", json.loads(before["job.json"]))
        self.assertFalse(any(name.endswith((".sh", ".pbs", "cluster.json")) for name in before))
        self.assertIn("workflow/resources/isostat", before)
        self.assertIn("assignments.csv", before)
        self.assertIn("experiment.csv", before)

    def test_quick_does_not_require_refinement_tools(self):
        quick = dict(task_preset="conformers_only", modules=dict(conformer_weight="gfn2_energy"))
        self.site["software"] = {k: self.site["software"][k] for k in ("crest", "obabel", "isostat")}
        self.create(edits=quick)
        self.assertEqual(self.probe.call_args.args[1], "quick")
        self.assertTrue(self.probe.call_args.kwargs["project_report"])
        self.assertFalse(list((self.project / "参数预览").glob("*.inp")))

    def test_blocked_site_and_changed_facts_stop_before_publication(self):
        import local_project as local
        plan = local.preview(self.files, **self.facts)
        options = dict(self.facts, request=dict(REQUEST, cores=3))
        with self.assertRaisesRegex(ValueError, "stale"):
            local.create(self.project, self.files, plan_id=plan["plan_id"], **options)
        self.probe.side_effect = None
        self.probe.return_value = dict(status="blocked", items={"crest": {"status": "missing"}})
        with self.assertRaisesRegex(ValueError, "crest"):
            local.create(self.project, self.files, plan_id=plan["plan_id"], **self.facts)
        self.assertFalse(self.project.exists())

    def test_imported_permission_and_software_are_ignored(self):
        data = json.loads(self.files["studio_export.json"])
        data.update(allow_local_compute=True, workflow="external", software={"crest": "external"},
                    scheduler={"type": "pbs"}, python="external", commands="external")
        self.files["studio_export.json"] = json.dumps(data)
        self.create()
        cfg = json.loads((self.project / "job.json").read_bytes())
        self.assertEqual(cfg["software"]["crest"], self.site["software"]["crest"])
        self.assertFalse({"allow_local_compute", "scheduler", "workflow", "python", "commands"} & cfg.keys())
        self.assertFalse((self.project / "studio_cluster_steps.txt").exists())
        cfg["allow_local_compute"] = True
        for env in ({}, {"PBS_JOBID": "fake"}):
            with patch.dict(os.environ, env, clear=True), self.assertRaisesRegex(ValueError, "local"):
                nmrflow.execute("run", cfg, self.project / cfg["output"], self.project)
        before = snapshot(self.project)
        from progress_status import queue_text
        for action in (pc.submit, pc.submit_once, pc.status, pc.queue_guard, queue_text):
            with self.assertRaisesRegex(ValueError, "local"):
                action(self.project)
        self.assertEqual(snapshot(self.project), before)

    def test_ordinary_job_json_is_not_an_execution_permit(self):
        job = dict(allow_local_compute=True, candidates=[{"id": "A"}])
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "PBS"):
            nmrflow.execute("run", job, self.root / "out", self.root)
        self.assertFalse((self.root / "out").exists())

    def test_name_must_be_inside_trusted_work_root(self):
        import local_project as local
        plan = local.preview(self.files, **self.facts)
        with self.assertRaisesRegex(ValueError, "work_root"):
            local.create(self.root.parent / "outside", self.files, plan_id=plan["plan_id"], **self.facts)

    def test_source_and_facts_unchanged_on_rejected_consent(self):
        import local_project as local
        facts = dict(self.facts, edits={"cap": 7})
        original = copy.deepcopy((self.files, facts))
        plan = local.preview(self.files, **facts)
        with self.assertRaisesRegex(ValueError, "scientific"):
            local.create(self.project, self.files, plan_id=plan["plan_id"], **facts)
        self.assertEqual(original, (self.files, facts))
        self.assertFalse(self.project.exists())

    def test_cli_options_never_supply_approval_or_site(self):
        import local_project as local
        package = self.root / "bundle.zip"
        package.write_bytes(case_zip("merged"))
        opts = self.root / "options.json"
        values = dict(limits=LIMITS, request=REQUEST)
        opts.write_text(json.dumps(values), encoding="utf-8")
        inputs = ["--export", str(package), "--options", str(opts)]

        def call(action, *args):
            with redirect_stdout(io.StringIO()) as stream:
                local.main([action, "--site", "offline", *args])
            return json.loads(stream.getvalue())

        with patch("personal_site.load_site", return_value=self.site):
            plan = call("preview", *inputs)
            receipt = call("create", *inputs, "--plan-id", plan["plan_id"], str(self.project))
            self.assertEqual(call("check", str(self.project)), receipt)
            for key in ("site", "software", "accept_changes", "allow_local_compute"):
                opts.write_text(json.dumps({**values, key: True}), encoding="utf-8")
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "options"):
                    call("preview", *inputs)

    def test_api_rejects_undeclared_paths_before_any_probe(self):
        import local_project as local
        with self.assertRaises(ValueError):
            local.preview({**self.files, "../extra": "text"}, **self.facts)
        self.probe.assert_not_called()
