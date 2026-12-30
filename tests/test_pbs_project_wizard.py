"""B32. Test the same exporter, constructor and frozen scripts as the existing PBS path."""
from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import check_pbs_site
from pbs_project import Upload
from simlab.project_flow import bundle, private_site, upload


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("no dispatch")))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("offline only")))
        self.target = private_site(self.root)

    def test_approved_projection_and_refinement(self):
        raw = bundle(2, False)
        basic = Upload(self.target, raw)
        plan = basic.preview()
        self.assertEqual(sorted(plan["files"]), ["inputs/A.pdb", "inputs/A.sdf", "inputs/B.pdb",
                                                 "inputs/B.sdf", "studio_export.json"])
        self.assertNotIn("experiment.csv", plan["files"])
        self.assertIsNone(basic.manifest["experiment"])
        paired = Upload(self.target, raw, "paired")
        self.assertTrue({"assignments.csv", "experiment.csv"} <= paired.preview()["files"].keys())
        with self.assertRaises(ValueError):
            paired.freeze(plan["request"])
        self.assertFalse(paired.project.exists())
        self.assertEqual(paired.freeze(paired.request)["kind"], "refine")
        self.assertEqual(paired.sent, paired.preview()["bytes"])
        self.assertFalse((paired.project / "cluster_bootstrap.sh").exists())

    def test_quick_legacy_and_multi_candidate_are_frozen(self):
        for n in (1, 5):
            op = upload(self.root, n)
            receipt = op.freeze(op.request)
            self.assertEqual(receipt["candidates"], n)
            self.assertEqual(receipt["kind"], "quick")
            if n == 1:
                self.assertEqual(0, check_pbs_site.main([str(op.project)], registered_config=self.target.config))
            job = json.loads((op.project / "job.json").read_bytes())
            self.assertEqual([job[k] for k in ("cores", "memory_gb", "orca_maxcore_mb")], [4, 12, 2048])
            script = op.project / "workflow/run_nmr.pbs"
            self.assertIn(str(op.project / "workflow"), script.read_text("utf8"))
            script.write_text("wrong", encoding="utf8")
            with self.assertRaises(ValueError):
                op.freeze(op.request)

    def test_interrupted_upload_reopens_one_project(self):
        op = upload(self.root)
        def fail(name, data, path):
            if name == "inputs/B.pdb":
                path.write_bytes(data[:4])
                raise ConnectionError
            path.write_bytes(data)

        with self.assertRaises(ConnectionError):
            op.freeze(op.request, send=fail)
        self.assertFalse(op.project.exists())
        sent = op.sent
        self.assertGreater(sent, 0)
        reopen = upload(self.root)
        result = reopen.freeze(op.request)
        # Multiple candidates deliberately share the same coordinate bytes.
        self.assertGreaterEqual(reopen.reused, sent)
        self.assertEqual(reopen.reused + reopen.sent, op.preview()["bytes"])
        unique = {f["sha256"]: f["bytes"] for f in op.preview()["files"].values()}
        self.assertEqual(sent + reopen.sent, sum(unique.values()))
        # File name, ZIP container and transport response are not project identity.
        raw = io.BytesIO(bundle())
        with zipfile.ZipFile(raw, "a") as z:
            z.writestr("unrelated/old-project/job.json", "do not upload")
        reloaded = Upload(self.target, raw.getvalue())
        self.assertEqual(result, reloaded.freeze(op.request))
        self.assertEqual(reloaded.sent, 0)
        self.assertEqual(list(self.root.glob("p-*")), [op.project])

    def test_corruption_changed_target_and_misdirection_stop(self):
        op = upload(self.root)
        with self.assertRaises(ValueError):
            op.freeze(op.request, send=lambda n, b, p: p.write_bytes(b"x" * len(b)))
        self.assertFalse(op.project.exists())
        other = Upload(replace(self.target, owner="second"), bundle())
        with self.assertRaises(ValueError):
            other.freeze(op.request)
        with self.assertRaises(ValueError):
            Upload(replace(self.target, argv=("-q", "bad")), bundle())
        settings = json.loads(self.target.config.read_bytes())
        settings["modules"] = ["changed"]
        self.target.config.write_text(json.dumps(settings), encoding="utf8")
        with self.assertRaises(ValueError):
            op.freeze(op.request)
        self.assertFalse(op.project.exists())

    def test_identity_drift_injected_module_and_hard_link(self):
        op = upload(self.root)
        op.target = replace(self.target, owner="other")
        with self.assertRaises(ValueError):
            op.freeze(op.request)
        self.assertFalse(op.project.exists())
        op.target = self.target
        op.freeze(op.request)
        extra = op.project / "workflow/shadow.py"
        extra.touch()
        with self.assertRaises(ValueError):
            op.verify()
        extra.unlink()
        os.link(op.project / "workflow/nmrflow.py", self.root / "alias")
        with self.assertRaises(ValueError):
            op.verify()

    def test_linked_staging_and_malicious_archives(self):
        op = upload(self.root)
        op.parts.mkdir()
        item = next(iter(op.preview()["files"].values()))
        os.link(self.target.config, op.parts / item["sha256"])
        with self.assertRaises(ValueError):
            op.freeze(op.request)
        self.assertFalse(op.project.exists())
        for name in ("../wrong", "confonmr_portable/inputs/a.sdf", "shadow/studio_export.json"):
            raw = io.BytesIO(bundle())
            with zipfile.ZipFile(raw, "a") as z:
                z.writestr(name, "ignored")
            with self.assertRaises(ValueError):
                Upload(self.target, raw.getvalue())
