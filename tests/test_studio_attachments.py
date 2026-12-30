"""T37. P09-compatible multi-sample releases, served only to the registered owner."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import conformer_exports
import report_store
from test_studio_control import request, start


FILE = "module_exports/conformers/A/populations.csv"


def publish(project, digit, *, extra=None):
    """A minimal existing schema-1 release. No new publication features required."""
    version = "release_" + digit * 32
    root = project / "results" / version
    rows = []
    for sample in ("one", "two"):
        folder = root / sample
        (folder / FILE).parent.mkdir(parents=True)
        (folder / FILE).write_bytes((sample + digit).encode())
        (folder / "weighted_shielding.csv").write_bytes(b"private")
        (folder / "model_experiment.csv").write_bytes(b"not declared")
        page = f'<a href="{FILE}">link</a>'
        if sample == "one" and extra:
            name, value = extra
            (folder / name).write_bytes(json.dumps(value).encode())
            page += f'<a href="{name}">extra</a>'
            if name.endswith("/summary.json"):
                page += "<td>" + value["A"]["exclusions"][0]["reason"] + "</td>"
        (folder / "诊断报告.html").write_text(page, encoding="utf8")
        rows.append(dict(sample=sample, folder=sample, report=sample + "/诊断报告.html",
                         result=f"results/{version}/{sample}", inputs=f"results/{version}/_inputs_{sample}"))
    inputs = dict(authority="pbs", freeze_id=None, config=dict(candidates=[dict(id="A")]),
                  candidates={"A": dict(manifest="a"*64, artifacts="b"*64, input_sha256="c"*64)},
                  samples=[dict(sample=r["sample"]) for r in rows])
    manifest = dict(schema=1, version=version, inputs=inputs, input_sha256=report_store.fingerprint(inputs),
                    samples=rows, files=report_store.inventory(root),
                    attachments={"attachment-1": "one/" + FILE, "attachment-2": "two/" + FILE})
    if extra:
        manifest["attachments"] = {"attachment-1": "one/" + FILE, "attachment-2": "one/" + extra[0],
                                   "attachment-3": "two/" + FILE}
    raw = (report_store.encoded(manifest) + "\n").encode()
    (root / "manifest.json").write_bytes(raw)
    pointer = dict(version=version, input_sha256=manifest["input_sha256"],
                   manifest_sha256=hashlib.sha256(raw).hexdigest())
    (root.parent / "latest.json").write_text(report_store.encoded(pointer), encoding="utf8")
    return root


@contextmanager
def opened_paths():
    opened = []
    original = io.open

    def observe(path, *args, **kwargs):
        opened.append(Path(path))
        return original(path, *args, **kwargs)

    with patch("io.open", observe):
        yield opened


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = self.tmp / "project"
        self.root = publish(self.project, "a")
        self.folder = self.root / "one"
        self.file = self.folder / FILE
        self.server = start(self, local_control=True)
        self.control = self.server.control
        self.headers = [("Host", self.server.url[7:]), ("Authorization", "Bearer " + self.control.issue("alice"))]
        self.base, self.key = self.register("one")
        self.url = self.base + "/files/" + self.key

    def get(self, path, headers=None):
        return request(self.server, "GET", path, self.headers if headers is None else headers)

    def register(self, sample):
        rid = self.control.register_report("alice", self.project, sample)
        base = "/api/reports/" + rid
        code, body = self.get(base)
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual(set(data), {"html", "files"})
        self.assertEqual(len(data["files"]), 1)
        key, = data["files"]
        self.assertNotIn(b"weighted_shielding", body)
        self.assertNotIn(b"model_experiment", body)
        return base, key

    def denied(self, path, headers=None, expected=404):
        status, body = self.get(path, headers)
        self.assertEqual(status, expected)
        self.assertEqual(json.loads(body), {"ok": False})

    def test_owner_report_and_sample_are_checked_before_open(self):
        second, key = self.register("two")
        copy, another = self.register("one")
        plain = self.control.register("alice", "report")
        self.assertEqual(len({key, another, self.key}), 3)
        self.assertEqual(self.get(second + "/files/" + key), (200, b"twoa"))
        other = [self.headers[0], ("Authorization", "Bearer " + self.control.issue("bob"))]
        with opened_paths() as opened:
            for path in (self.base, self.url):
                self.denied(path, other)
                self.denied(path, self.headers[:1], 403)
                self.denied(path, self.headers + [("Origin", "null")], 403)
            for base in (second, copy, "/api/reports/" + plain, "/api/reports/" + "0" * 32):
                self.denied(base + "/files/" + self.key)
            self.assertEqual(opened, [])

    def test_reject_unlisted_names_paths_and_aliases_without_reading(self):
        with opened_paths() as opened:
            for key in ["weighted_shielding.csv", "model_experiment.csv", "attachment-1", "manifest.json",
                        FILE, "../two/" + FILE, "%2e%2e%2fprivate", "0"*32, self.key+"?file=other",
                        self.key+"/x", self.key+"%00", "C:/external", "%2f" + self.key]:
                self.denied(self.base + "/files/" + key)
            self.assertEqual(opened, [])
        with opened_paths() as opened:
            self.assertEqual(self.get(self.url), (200, b"onea"))
        self.assertIn(self.file, opened)
        self.assertLessEqual(set(opened), {self.root / "manifest.json", self.folder / "诊断报告.html", self.file})

    def test_advance_pointer_does_not_retarget_a_registered_report(self):
        publish(self.project, "b")
        new, key = self.register("one")
        self.assertEqual(self.get(new + "/files/" + key), (200, b"oneb"))
        self.assertEqual(self.get(self.url), (200, b"onea"))
        self.denied(self.base + "/files/" + key)

    def test_route_must_be_selected_independently_and_cannot_upgrade_legacy_or_replay(self):
        pointer = self.root.parent / "latest.json"
        path = self.root / "manifest.json"
        original = json.loads(path.read_bytes())
        for authority in (None, "unknown", "managed", "replay"):
            with self.subTest(authority=authority):
                inputs = dict(original["inputs"], authority=authority)
                if authority is None:
                    del inputs["authority"]
                manifest = dict(original, inputs=inputs, input_sha256=report_store.fingerprint(inputs))
                raw = (report_store.encoded(manifest) + "\n").encode()
                path.write_bytes(raw)
                pointer.write_text(report_store.encoded(dict(version=manifest["version"],
                    input_sha256=manifest["input_sha256"], manifest_sha256=hashlib.sha256(raw).hexdigest())))
                self.assertEqual(report_store.latest(self.project), manifest)
                with self.assertRaises(ValueError):
                    self.control.register_report("alice", self.project, "one")
        rid = self.control.register_report("alice", self.project, "one", authority="replay")
        self.assertEqual(self.get("/api/reports/" + rid)[0], 200)
        other = [self.headers[0], ("Authorization", "Bearer " + self.control.issue("bob"))]
        self.denied("/api/reports/" + rid, other)

    def test_replaced_report_links_block_old_downloads(self):
        (self.folder / "诊断报告.html").write_bytes(b'<a href="weighted_shielding.csv">changed</a>')
        with opened_paths() as opened:
            self.denied(self.base)
            self.denied(self.url)
            self.assertNotIn(self.file, opened)

    def test_replaced_manifest_blocks_preview_and_download(self):
        (self.root / "manifest.json").write_bytes(b"{}")
        self.denied(self.base)
        self.denied(self.url)

    def test_identical_copy_is_still_a_replacement(self):
        replacement = self.tmp / "copy"
        replacement.write_bytes(self.file.read_bytes())
        os.replace(replacement, self.file)
        self.denied(self.url)

    def test_same_length_corruption_and_missing_file(self):
        before = self.file.stat()
        self.file.write_bytes(b"evil")
        os.utime(self.file, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.denied(self.url)
        self.file.unlink()
        self.denied(self.url)

    def test_hard_link_and_open_time_change_are_rejected(self):
        alias = self.tmp / "alias"
        os.link(self.file, alias)
        with opened_paths() as opened:
            self.denied(self.url)
            self.assertNotIn(self.file, opened)
        alias.unlink()
        original = io.open

        def link_before_open(path, *args, **kwargs):
            if Path(path) == self.file:
                os.link(self.file, alias)
            return original(path, *args, **kwargs)

        with patch("io.open", link_before_open):
            self.denied(self.url)
        self.assertTrue(alias.exists())

    def test_parent_redirect_is_rejected_before_opening_the_leaf(self):
        parent = self.file.parent
        outside = self.tmp / "outside"
        parent.rename(outside)
        try:
            parent.symlink_to(outside, target_is_directory=True)
        except OSError:
            # Restricted Windows accounts can still exercise reparse metadata.
            outside.rename(parent)
            original = Path.lstat

            def reparse(path):
                meta = original(path)
                if path == parent:
                    class Link:
                        st_mode = meta.st_mode
                        st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT
                    return Link()
                return meta

            self.enterContext(patch.object(Path, "lstat", reparse))
        with opened_paths() as opened:
            self.denied(self.url)
            self.assertNotIn(self.file, opened)

    def test_changing_session_during_io_discards_bytes(self):
        original = io.open

        def revoke(path, *args, **kwargs):
            if Path(path) == self.file:
                headers = self.headers + [("Origin", self.server.url), ("Content-Length", "0")]
                status, _ = request(self.server, "POST", "/api/session/revoke", headers)
                self.assertEqual(status, 200)
            return original(path, *args, **kwargs)

        with patch("io.open", revoke):
            self.denied(self.url, expected=403)
        with opened_paths() as opened:
            self.denied(self.base, expected=403)
            self.assertEqual(opened, [])

    def test_old_private_coupling_log_disables_only_that_link(self):
        name = "reproducibility_manifest.json"
        value = dict(coupling_provenance=[dict(path="/private/trace.log")])
        root = publish(self.project, "c", extra=(name, value))
        base, key = self.register("one")
        data = json.loads(self.get(base)[1])
        self.assertIn('aria-disabled="true"', data["html"])
        self.assertNotIn(name, data["html"])
        self.assertEqual(self.get(base + "/files/" + key), (200, b"onec"))
        self.assertEqual(json.loads((root / "one" / name).read_bytes()), value)

    def test_old_page_with_private_exclusion_requires_republishing(self):
        value = dict(A=dict(exclusions=[dict(reason="/private/freq.log: imaginary/zero frequencies -5.2")]))
        publish(self.project, "d", extra=("module_exports/conformers/summary.json", value))
        report_store.latest(self.project)
        with self.assertRaisesRegex(ValueError, "Republish"):
            self.control.register_report("alice", self.project, "one")

    def test_export_keeps_exclusion_evidence_without_local_paths(self):
        reasons = ["imaginary/zero frequencies -5.2", "ORCA optimization not converged",
                   "Excluded from NMR by ΔG window (6.32 > 5.00 kcal/mol)"]
        private = ["/private/a b/freq.log: " + reasons[0], "R:\\private\\opt.log: " + reasons[1], reasons[2]]
        source = dict(candidate="A", config=dict(shermo=dict(T=298.15)),
                      exclusions=[dict(id="c0002", reason=r) for r in private],
                      records=[dict(id="c0001", weight=1.0, gibbs_hartree=-1, geometry=[["H", 0, 0, 0]])])
        summary = conformer_exports.export_candidate(source, self.tmp / "export", 1)
        self.assertEqual([r["reason"] for r in summary["exclusions"]], reasons)
        self.assertEqual([r["reason"] for r in source["exclusions"]], private)

    def test_legacy_roots_stay_limited_and_never_use_the_new_registry(self):
        old = start(self, report_root=self.folder)
        default = start(self)
        page = self.folder / "诊断报告.html"
        named = self.folder / "named.html"
        named.write_bytes(page.read_bytes())

        def legacy(server, path, name=None):
            route = "/report" if name is None else "/report-artifact"
            query = dict(path=str(path))
            if name is not None:
                query["file"] = name
            return request(server, "GET", route+"?"+urlencode(query), [("Host", server.url[7:])])

        self.assertEqual(legacy(default, page)[0], 200)
        self.assertEqual(legacy(default, named)[0], 400)
        self.assertEqual(legacy(old, named)[0], 200)
        self.assertEqual(legacy(old, self.root / "two/诊断报告.html")[0], 400)
        self.assertEqual(legacy(old, named, "model_experiment.csv"), (200, b"not declared"))
        for name in ("weighted_shielding.csv", FILE, "../two/model_experiment.csv"):
            self.assertEqual(legacy(old, named, name)[0], 400)
        self.assertEqual(request(old, "GET", self.url, [("Host", old.url[7:]), self.headers[1]])[0], 404)
        legacy_file = self.folder / "model_experiment.csv"
        legacy_file.unlink()
        os.link(self.folder / "weighted_shielding.csv", legacy_file)
        with opened_paths() as opened:
            self.assertEqual(legacy(old, named, legacy_file.name)[0], 400)
            self.assertEqual(opened, [])
        legacy_file.unlink()
        legacy_file.mkdir()
        named.unlink()
        named.mkdir()
        for path, name in [(page, legacy_file.name), (named, None)]:
            with self.subTest(name=name):
                status, body = legacy(old, path, name)
                self.assertEqual(status, 400)
                self.assertNotIn(self.tmp.name, json.loads(body)["error"])
