"""Read-only report capability tests. No SSH, site credentials or scientific executables."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pbs_report_library import Library, Remote, catalog
from pbs_report_site import Projection, _clean
from pbs_release import Export
from report_origin import fingerprint
from simlab.delivery_flow import DeliveryLab


class Fixture:
    def __init__(self, root):
        lab = DeliveryLab(root, site="1"*64, account="2"*64, project="3"*64, candidates=("A",), large=True)
        lab.publish()
        proof = "4"*64
        release = replace(lab.release, execution=fingerprint([proof, "refine", lab.release.pointer]))
        self.enabled = True
        self.source = Projection(Export(lab.remote, release, "derived", authorize=lambda *_: self.enabled))
        self.row = dict(pin=self.source.pin, proof=proof, mode="refine")
        self.fail = None
        self.log = []

    def call(self, action, **request):
        self.log.append(action)
        if self.fail == len(self.log):
            raise ConnectionError()
        if action == "reports":
            return dict(items=[self.row])
        return json.loads(json.dumps(self.source.respond(action, request)))


class ReportFlow(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.host = Fixture(self.root)
        self.lib = Library(self.root / "desk")
        self.pin = self.host.row["pin"]

    def remote(self):
        return Remote(self.host.call, self.host.row)

    def test_filter_and_reopen(self):
        self.assertEqual(catalog(self.host.call, "7"*64), [])
        self.assertEqual(catalog(self.host.call, self.host.row["proof"]), [self.host.row])
        r = self.remote()
        self.assertNotIn("report-block", self.host.log)
        self.assertEqual(len(r.index["files"]), 2)
        self.assertEqual(self.lib.save(r)["received"], r.size)
        self.assertEqual(self.lib.entries("7"*64), [])
        self.assertEqual(len(self.lib.entries(self.host.row["proof"])), 1)
        self.assertRaises(ValueError, self.lib.open, self.pin, "7"*64)
        self.assertEqual(self.lib.save(self.remote())["reused"], r.size)
        self.host.enabled = False
        view = Library(self.lib.base).open(self.pin)
        self.assertIn("On-site", view.preview()["html"])
        key, = view.preview()["files"]
        self.assertTrue(view.download(key).content.startswith(b"synthetic"))
        self.assertRaises(KeyError, view.download, "../private")

    def test_resume(self):
        self.host.fail = 3
        self.assertRaises(ConnectionError, self.lib.save, self.remote())
        self.assertFalse(self.lib.entries())
        self.assertRaises(ValueError, self.lib.open, self.pin)
        stats = self.lib.save(self.remote())
        self.assertGreater(stats["reused"], 0)
        self.assertGreater(stats["received"], 0)

    def test_expired_and_revoked(self):
        r = self.remote()
        r.until = 0
        self.assertRaises(ValueError, self.lib.save, r)
        r = self.remote()
        self.host.enabled = False
        self.assertRaises(PermissionError, self.lib.save, r)
        self.assertFalse(self.lib.entries())

    def test_damage_and_wrong_project(self):
        self.assertRaises(ValueError, Remote, self.host.call, dict(self.host.row, proof="0"*64))
        self.assertRaises(ValueError, Remote, self.host.call, dict(self.host.row, mode="quick"))
        self.lib.save(self.remote())
        data = self.lib.cache / self.pin / self.pin / "file-0"
        data.write_bytes(b"x"*data.stat().st_size)
        self.assertRaises(ValueError, self.lib.open, self.pin)
        self.assertRaises(ValueError, self.lib.save, self.remote())

    def test_unregistered_and_corrupt_block(self):
        self.assertRaises(ValueError, self.host.call, "report-block", pin=self.pin, file="private", number=0)
        self.assertRaises(ValueError, self.host.call, "review-report", pin=self.pin, path="anything")
        with patch.object(Remote, "read", return_value=b"damaged"):
            self.assertRaises(ValueError, self.lib.save, self.remote())
        self.assertFalse(self.lib.entries())

    def test_redaction_before_transfer(self):
        self.assertEqual(_clean("<p>结果目录：/home/demo</p>ok".encode(), True), b"ok")
        self.assertRaises(ValueError, _clean, b"data,/home/demo", False)


class GrantTests(unittest.TestCase):
    def test_endpoint_whitelist_expiry_replacement_and_pending_publication(self):
        import os
        import time
        from pbs_report_site import ReportDesk, inspect_project
        from simlab.delivery_flow import render
        import report_store
        import report_index

        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        lab = DeliveryLab(root, candidates=("A",))
        lab.publish()
        project = root / ("p-" + "1"*24)
        project.mkdir(mode=0o700)
        inputs = report_index.latest(lab.remote)["inputs"]
        inputs.update(resources={"runtime": "fixture"})
        report_store.publish(project, lambda: inputs, lambda *args: render(*args, large=False))
        manifest = report_index.latest(project)
        auto = dict(status="complete", result=dict(version=manifest["version"], status="prediction",
                    input_sha256=manifest["input_sha256"], samples=manifest["samples"]))
        (project / "过程文件").mkdir()
        (project / "过程文件/automatic_postprocess.json").write_text(json.dumps(auto), encoding="utf8")
        plan = dict(plan=dict(owner=dict(user="approved"), groups=[["A"]]))
        (project / "preflight.json").write_text(json.dumps(plan), encoding="utf8")
        if os.name == "nt":
            self.enterContext(patch("pbs_report_site.private"))
        proof, mode, projection = inspect_project(project, "approved", lambda *_: True)
        row = dict(pin=projection.pin, proof=proof, project=project.name, mode=mode)
        grant = dict(entries=[row], root=str(root), recipient="approved", expires=int(time.time())+900)
        path = root / "pbs-reports.json"
        path.write_text(json.dumps(grant), encoding="utf8")
        path.chmod(0o600)
        desk = ReportDesk(root/"src", "approved")
        def call(op, **req):
            return json.loads(json.dumps(desk.handle(op, req)))
        self.assertRaises(ValueError, ReportDesk(root/"src", "another").handle,"reports",{})
        self.assertRaises(ValueError, desk.handle,"submit",{})
        entry, = catalog(call, proof)
        self.assertNotIn("project", entry)
        source = Remote(call, entry)
        library = Library(root/"private")
        library.save(source)
        mark = project/".pbs-publishing"
        mark.touch()
        self.assertRaises(ValueError, source.check, final=True)
        self.assertEqual(len(library.open(row["pin"], proof).preview()["files"]), 1)
        path.write_text(json.dumps(dict(grant,expires=0)), encoding="utf8")
        self.assertRaises(ValueError, desk.handle,"reports",{})
