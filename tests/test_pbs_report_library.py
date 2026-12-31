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
    def __init__(self, root, *, mode="refine", candidate="A", proof="4"*64):
        lab = DeliveryLab(root, site="1"*64, account="2"*64, project="3"*64, candidates=(candidate,), large=True)
        lab.publish()
        release = replace(lab.release, execution=fingerprint([proof, mode, lab.release.pointer]))
        self.enabled = True
        self.source = Projection(Export(lab.remote, release, "derived", authorize=lambda *_: self.enabled))
        self.row = dict(pin=self.source.pin, proof=proof, mode=mode)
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

    def test_process_exit_before_index_commit(self):
        import subprocess
        import sys
        from dataclasses import asdict

        # Keep an older receipt live throughout the interrupted transfer.
        older = self.root / "older"
        older.mkdir()
        old = Fixture(older, mode="quick")
        self.lib.save(Remote(old.call, old.row))
        code = """
import json, os, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, "tests")
from test_pbs_report_library import Fixture
from pbs_report_library import Library, Remote, _release
from pbs_report_site import Projection
from pbs_release import Export
root = Path(sys.argv[1])
row, release = json.load(sys.stdin)
host = Fixture.__new__(Fixture)
host.row, host.log, host.fail = row, [], None
host.source = Projection(Export(root / "endpoint", _release(release), "derived", authorize=lambda *_: True))
replace = os.replace
def interrupt(src, dst):
    if Path(dst).name == "index.json" and Path(dst).parent.name == "pending-" + row["pin"]:
        os._exit(73)
    return replace(src, dst)
with patch("os.replace", interrupt):
    Library(root / "desk").save(Remote(host.call, row))
"""
        run = subprocess.run([sys.executable, "-B", "-c", code, self.root],
                             cwd=Path(__file__).resolve().parents[1], timeout=45,
                             input=json.dumps([self.host.row, asdict(self.host.source.release)]).encode())
        self.assertEqual(run.returncode, 73)
        self.assertEqual(len(self.lib.entries()), 1)
        self.assertTrue(self.lib.open(old.row["pin"]).preview())
        for _ in range(2):
            src = self.remote()
            stats = self.lib.save(src)
            self.assertEqual((stats["received"], stats["reused"]), (0, src.size))
        self.assertNotIn("report-block", self.host.log)
        self.assertEqual(sum(e["pin"] == self.pin for e in self.lib.entries()), 1)
        self.assertTrue(self.lib.open(self.pin).preview())
        self.assertTrue(self.lib.open(old.row["pin"]).preview())

    def test_unknown_staging_file_is_never_removed_or_published(self):
        self.host.fail = 3
        self.assertRaises(ConnectionError, self.lib.save, self.remote())
        extra = self.lib.cache / self.pin / ("pending-" + self.pin) / "tmp-unknown"
        extra.write_bytes(b"unknown")
        self.assertRaisesRegex(ValueError, "inventory", self.lib.save, self.remote())
        self.assertEqual(extra.read_bytes(), b"unknown")
        self.assertFalse(self.lib.entries())

    def test_mode_and_legacy_receipts(self):
        for mode in ("quick", "refine"):
            root = self.root / mode
            root.mkdir()
            host = Fixture(root, mode=mode)
            lib = Library(root / "lib")
            pin, proof = host.row["pin"], host.row["proof"]
            lib.save(Remote(host.call, host.row))
            host.log.clear()
            self.assertEqual(Library(lib.base).entries()[0]["mode"], mode)
            self.assertTrue(lib.open(pin, proof).preview())
            path = lib.registry / (pin + ".json")
            row = json.loads(path.read_bytes())
            row["mode"] = "refine" if mode == "quick" else "quick"
            path.write_text(json.dumps(row))
            self.assertEqual(lib.entries(), [None])
            self.assertRaises(ValueError, lib.open, pin)
            self.assertRaises(ValueError, lib.open, pin, proof)
            del row["schema"], row["proof"]
            path.write_text(json.dumps(row))
            self.assertIsNone(lib.entries()[0]["mode"])
            self.assertFalse(lib.entries(proof))
            self.assertRaises(ValueError, lib.open, pin, proof)
            self.assertTrue(lib.open(pin).preview())
            self.assertFalse(host.log)
            self.assertEqual(lib.save(Remote(host.call, host.row))["received"], 0)
            self.assertEqual(lib.entries(proof)[0]["mode"], mode)
            self.assertRaises(ValueError, lib.open, pin, "9"*64)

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
    def freeze(self, mode):
        import os
        import test_pbs_live_station as station
        from report_publication import project_reader, render_resources
        from science_config import resolve_calculation_paths
        from hashlib import sha256

        case = station.PrivateSite()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.spec["mode"] = mode
        case.create()
        self.project, = case.root.glob("p-*")
        project = self.project
        path = project / "preflight.json"
        plan = json.loads(path.read_bytes())
        self.owner = plan["plan"]["owner"]["user"]
        if os.name == "nt":
            # PrivateSite skips the Linux line-ending checks on Windows.
            self.enterContext(patch("pbs_report_site.private"))
            from runtime_files import pbs_frozen_names
            plan["files"] = {name: sha256((project / name).read_bytes()).hexdigest()
                             for name in pbs_frozen_names(project)}
            path.write_text(json.dumps(plan), encoding="utf8")
        self.inputs = dict(schema=1, authority="pbs", freeze_id=None, resources=render_resources(),
                           config=resolve_calculation_paths(project_reader()(project)[1], project),
                           samples=[dict(sample="single", paired=False)],
                           candidates={"Sample": dict(input_sha256=plan["files"]["inputs/Sample.sdf"],
                                                      manifest="2"*64, artifacts="3"*64)})
        self.status = "prediction" if mode == "refine" else "conformers_only"
        return case.root

    def publish(self, *, paired=False):
        from simlab.delivery_flow import render
        import report_store

        def build(*args):
            rows, files = render(*args, large=False)
            if paired is not None:
                rows[0]["paired"] = paired
            return rows, files

        manifest = report_store.publish(self.project, lambda: self.inputs, build)
        auto = dict(status="complete", result=dict(version=manifest["version"], status=self.status,
                    input_sha256=manifest["input_sha256"], samples=manifest["samples"]))
        out = self.project / "过程文件"
        out.mkdir(exist_ok=True)
        (out / "automatic_postprocess.json").write_text(json.dumps(auto), encoding="utf8")

    def inspect(self):
        from pbs_report_site import inspect_project
        return inspect_project(self.project, self.owner, lambda *_: True)

    def test_quick_and_same_name_wrong_input_or_protocol(self):
        self.freeze("quick")
        self.publish()
        self.assertEqual(self.inspect()[1], "quick")
        source = self.inputs["candidates"]["Sample"]
        original = source["input_sha256"]
        source["input_sha256"] = "0"*64
        self.publish()
        self.assertRaisesRegex(ValueError, "candidate input", self.inspect)
        source["input_sha256"] = original
        self.status = "prediction"
        self.publish()
        self.assertRaisesRegex(ValueError, "mode", self.inspect)

    def test_refine_requires_exact_method_and_unpaired_evidence(self):
        self.freeze("refine")
        self.publish(paired=None)
        self.assertRaisesRegex(ValueError, "mixed publication", self.inspect)
        self.inputs["config"]["methods"].append("NMR_acc")
        self.publish()
        self.assertRaisesRegex(ValueError, "configuration", self.inspect)
        self.inputs["config"]["methods"].pop()
        self.publish()
        self.assertEqual(self.inspect()[1], "refine")
        (self.project / "job.json").write_bytes(b"{}")
        self.assertRaisesRegex(ValueError, "Frozen file", self.inspect)

    def test_pdb_requires_matching_frozen_reference_sdf(self):
        from hashlib import sha256
        from science_config import resolve_calculation_paths

        self.freeze("refine")
        project = self.project
        record = json.loads((project / "preflight.json").read_bytes())

        def write(name, data):
            (project / name).write_bytes(data)
            record["files"][name] = sha256(data).hexdigest()

        name = "inputs/Sample.pdb"
        write(name, b"REMARK synthetic primary input\nEND\n")
        job = json.loads((project / "job.json").read_bytes())
        job["candidates"][0]["input"] = name
        write("job.json", json.dumps(job).encode())
        record["plan"]["settings"] = fingerprint(job)
        record["receipt"]["config_sha256"] = record["files"]["job.json"]
        write("pbs-freeze.json", json.dumps(record["receipt"]).encode())
        (project / "preflight.json").write_bytes(json.dumps(record).encode())
        self.inputs["config"] = resolve_calculation_paths(job, project)
        source = self.inputs["candidates"]["Sample"]
        source["input_sha256"] = record["files"][name]
        for value in (None, "0"*64, record["files"]["inputs/Sample.sdf"]):
            if value is not None:
                source["sdf_sha256"] = value
            self.publish()
            if value == record["files"]["inputs/Sample.sdf"]:
                self.assertEqual(self.inspect()[1], "refine")
            else:
                self.assertRaisesRegex(ValueError, "reference SDF", self.inspect)

    def registered(self, mode):
        import time
        from pbs_report_site import ReportDesk

        root = self.freeze(mode)
        project = self.project
        self.publish()
        proof, actual_mode, projection = self.inspect()
        self.assertEqual(actual_mode, mode)
        row = dict(pin=projection.pin, proof=proof, project=project.name, mode=mode)
        grant = dict(entries=[row], root=str(root), recipient=self.owner, expires=int(time.time())+900)
        path = root / "pbs-reports.json"
        path.write_text(json.dumps(grant), encoding="utf8")
        path.chmod(0o600)
        desk = ReportDesk(root/"src", self.owner)
        def call(op, **req):
            return json.loads(json.dumps(desk.handle(op, req)))
        self.assertRaises(ValueError, ReportDesk(root/"src", "another").handle,"reports",{})
        self.assertRaises(ValueError, desk.handle,"submit",{})
        entry, = catalog(call, proof)
        self.assertNotIn("project", entry)
        source = Remote(call, entry)
        return project, call, entry, source, Library(root/"private"), path

    def verify_delivery_after_changes(self, mode):
        project, call, entry, source, library, grant = self.registered(mode)
        pin, proof = entry["pin"], entry["proof"]
        frozen = json.loads((project / "preflight.json").read_bytes())["files"]
        grant_before = grant.read_bytes()
        library.save(source)
        for name in ("project.ini", "程序版本SHA256.json"):
            with self.subTest(mode=mode, name=name):
                path = project / name
                original = path.read_bytes()
                if name == "project.ini":
                    changed = original.replace(b"cores = 4", b"cores = 3")
                else:
                    versions = json.loads(original)
                    versions["nmrflow.py"] = "0"*64
                    changed = json.dumps(versions).encode()
                self.assertNotEqual(original, changed)
                try:
                    path.write_bytes(changed)
                    self.assertRaisesRegex(ValueError, "Frozen file", self.inspect)
                    self.assertRaises(ValueError, source.check, final=True)
                    self.assertRaises(ValueError, Remote, call, entry)
                    self.assertRaises(ValueError, source.read, next(iter(source.index["files"])), 0)
                    self.assertRaises(ValueError, library.save, source)
                    self.assertEqual(grant.read_bytes(), grant_before)
                    self.assertEqual(path.read_bytes(), changed)
                    self.assertTrue(library.open(pin, proof).preview())
                finally:
                    path.write_bytes(original)
                current, kind, report = self.inspect()
                self.assertEqual((current, kind, report.pin), (proof, mode, pin))
                self.assertEqual(library.save(Remote(call, entry))["received"], 0)
        # Recheck every other frozen member, including scripts and preview decks.
        for name in sorted(frozen.keys() - {"project.ini", "程序版本SHA256.json"}):
            with self.subTest(mode=mode, name=name):
                path = project / name
                original = path.read_bytes()
                try:
                    path.write_bytes(original + b"\n")
                    self.assertRaises(ValueError, self.inspect)
                    self.assertRaises(ValueError, source.check, final=True)
                finally:
                    path.write_bytes(original)
        source.check(final=True)

    def test_quick_frozen_inventory_during_delivery(self):
        self.verify_delivery_after_changes("quick")

    def test_refine_frozen_inventory_during_delivery(self):
        self.verify_delivery_after_changes("refine")

    def test_missing_and_unexpected_frozen_members_block_delivery(self):
        project, _, _, source, _, _ = self.registered("refine")
        preflight = project / "preflight.json"
        before = preflight.read_bytes()

        def rejected():
            self.assertRaises(ValueError, self.inspect)
            self.assertRaises(ValueError, source.check, final=True)

        # Never omit a required file or accept an arbitrary path from preflight.
        for key in ("project.ini", "../foreign"):
            with self.subTest(key=key):
                record = json.loads(before)
                if key == "project.ini":
                    del record["files"][key]
                else:
                    record["files"][key] = "1"*64
                try:
                    preflight.write_bytes(json.dumps(record).encode())
                    self.assertRaisesRegex(ValueError, "inventory", self.inspect)
                    rejected()
                finally:
                    preflight.write_bytes(before)
        try:
            preflight.write_bytes(b'{"files":{},' + before[1:])
            self.assertRaisesRegex(ValueError, "Duplicate", self.inspect)
        finally:
            preflight.write_bytes(before)
        for name in ("inputs/extra.sdf", "参数预览/extra.inp"):
            extra = project / name
            with self.subTest(extra=name):
                self.assertFalse(extra.exists())
                try:
                    extra.write_bytes(b"unexpected")
                    rejected()
                finally:
                    extra.unlink()
        deck = project / "参数预览/NMR_fast.inp"
        original = deck.read_bytes()
        try:
            deck.unlink()
            rejected()
        finally:
            deck.write_bytes(original)
        # Runtime submission history is outside both immutable inventories.
        (project / "workflow/submissions.tsv").write_bytes(b"synthetic\n")
        self.assertEqual(self.inspect()[2].pin, source.pin)
        source.check(final=True)

    def test_workflow_and_publication_must_match_frozen_programs(self):
        from hashlib import sha256

        project, call, entry, source, _, _ = self.registered("refine")
        for name in ("nmrflow.py", "config/cluster.json", "resources/isostat"):
            with self.subTest(workflow=name):
                path = project / "workflow" / name
                original = path.read_bytes()
                try:
                    path.write_bytes(original + b"\n")
                    self.assertRaises(ValueError, self.inspect)
                    self.assertRaises(ValueError, source.check, final=True)
                finally:
                    path.write_bytes(original)
                self.assertEqual(Remote(call, entry).pin, source.pin)

        # Changing the manifest and its preflight file hash together must
        # still disagree with the independent freeze receipt.
        manifest = project / "程序版本SHA256.json"
        preflight = project / "preflight.json"
        before, proof = manifest.read_bytes(), preflight.read_bytes()
        record = json.loads(proof)
        altered = dict(json.loads(before), unexpected="0"*64)
        try:
            manifest.write_bytes(json.dumps(altered).encode())
            record["files"][manifest.name] = sha256(manifest.read_bytes()).hexdigest()
            preflight.write_bytes(json.dumps(record).encode())
            with self.subTest(workflow="extra manifest key"):
                self.assertRaises(ValueError, self.inspect)
        finally:
            manifest.write_bytes(before)
            preflight.write_bytes(proof)
        source.check(final=True)

        resources = self.inputs["resources"]
        for key, change in (("nmrflow.py", "0"*64), ("VERSION", None), ("foreign.py", "0"*64)):
            with self.subTest(resource=key):
                self.inputs["resources"] = dict(resources)
                if change is None:
                    del self.inputs["resources"][key]
                else:
                    self.inputs["resources"][key] = change
                self.publish()
                self.assertRaisesRegex(ValueError, "resources", self.inspect)
        self.inputs["resources"] = resources
        self.publish()
        self.assertEqual(self.inspect()[1], "refine")

    def test_endpoint_whitelist_expiry_replacement_and_pending_publication(self):
        project, call, row, source, library, path = self.registered("refine")
        grant = json.loads(path.read_bytes())
        proof = row["proof"]
        library.save(source)
        original = (project / "inputs/Sample.sdf").read_bytes()
        (project / "inputs/Sample.sdf").write_bytes(original + b"\n")
        self.assertRaisesRegex(ValueError, "Frozen file", source.check, final=True)
        (project / "inputs/Sample.sdf").write_bytes(original)
        source.check(final=True)
        mark = project/".pbs-publishing"
        mark.touch()
        self.assertRaises(ValueError, source.check, final=True)
        self.assertEqual(len(library.open(row["pin"], proof).preview()["files"]), 1)
        path.write_text(json.dumps(dict(grant,expires=0)), encoding="utf8")
        self.assertRaises(ValueError, call, "reports")
