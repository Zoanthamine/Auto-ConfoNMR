"""B24 — project only approved structured diagnostics, never copy logs."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch

import release_summary as s


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Sharing(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = root / "private"
        self.src.mkdir()
        self.out = root / "bundle"
        self.mark = "sample-Z9account"
        self.good = dict(version="5.0.0-rc2", environment="simulation", stage="query",
                         exit_code=0, counts={"calls": 2, "accepted": 0}, error_class="none")

    def put(self, name, value):
        f = self.src / name
        f.write_text(json.dumps(value), encoding="utf8")
        return f

    def test_projection_preserves_only_the_two_diagnostics(self):
        text = self.mark + " C:/data/run user@host.example 734.server"
        self.put("success.json", dict(self.good, auth=text, stack={"error": [text]}))
        self.put("failure.json", dict(self.good, argv=[text], error_class="timeout",
                                      stage="transfer", exit_code=1, trace="Traceback " + text))
        self.put("unselected.json", self.good)
        for ext in (".html", ".log", ".exe", ".csv", ".json"):
            (self.src / (self.mark + ext)).write_text(text)
        for ext in (".xlsx", ".zip"):
            with zipfile.ZipFile(self.src / (self.mark + ext), "w") as z:
                z.writestr(self.mark + "/xl/sharedStrings.xml", text)
        before = {p: digest(p) for p in self.src.iterdir()}
        s.export(self.src, self.out, ["success.json", "failure.json"])
        self.assertEqual(before, {p: digest(p) for p in self.src.iterdir()})
        index = json.loads((self.out / "internal.json").read_bytes())
        self.assertEqual(len(index["inputs"]), len(before))
        public = self.out / "public"
        self.assertEqual({p.name for p in public.iterdir()}, {"summary.json", "manifest.json"})
        for path in public.iterdir():
            self.assertNotIn(self.mark.encode(), path.read_bytes())
            self.assertNotIn(b"734.server", path.read_bytes())
        rows = s.verify(public)
        self.assertIn(self.good, rows)
        self.assertIn(dict(self.good, stage="transfer", exit_code=1, error_class="timeout"), rows)
        self.assertEqual(len(rows), 2)

    def test_bad_fields_are_not_coerced_or_forwarded(self):
        for kw in [dict(version=self.mark), dict(environment="private-host"),
                   dict(exit_code=True), dict(exit_code=-1), dict(stage="../../"),
                   dict(counts={"calls": self.mark}), dict(counts={"token": 7}),
                   dict(counts={"calls": True}), dict(error_class=self.mark),
                   dict(exit_code=1, error_class="none"), dict(counts={"accepted": -1})]:
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                s.project(dict(self.good, **kw))
        with self.assertRaises(ValueError):
            s.project({"diagnostic": self.good})

    def test_digest_requires_independent_approval(self):
        checksum = "7" * 64
        value = dict(self.good, evidence_sha256=checksum, approved=[checksum])
        self.assertEqual(s.project(value), self.good)
        self.assertEqual(s.project(value, approved={checksum})["evidence_sha256"], checksum)
        with self.assertRaises(ValueError):
            s.project(value, approved={self.mark})

    @unittest.skipUnless(os.name == "nt", "NTFS streams")
    def test_extra_windows_streams(self):
        self.put("ok.json", self.good)
        for name in ("summary.json", "manifest.json", ""):
            with self.subTest(name=name):
                public = s.export(self.src, self.out.with_name(name or "folder"), ["ok.json"])
                Path(str(public / name) + ":audit").write_bytes(b"private")
                with self.assertRaises(ValueError):
                    s.verify(public)

    def test_invalid_input_cannot_create_partial_output(self):
        self.put("ok.json", self.good)
        for bad in [b"{", b"\xff", b'{"version":1,"version":2}', b'NaN', b'[]', b' ' * 70000]:
            (self.src / "bad.json").write_bytes(bad)
            with self.assertRaises(ValueError):
                s.export(self.src, self.out, ["ok.json", "bad.json"])
            self.assertFalse(self.out.exists())

    def test_scope_and_no_clobber(self):
        self.put("r.json", self.good)
        for names in [[], ["../r.json"], ["r.json","r.json"], ["r.xlsx"], ["absent.json"]]:
            with self.assertRaises(ValueError):
                s.export(self.src, self.out, names)
        for dst in (self.src / "out", self.src, self.src.parent):
            with self.assertRaises(ValueError):
                s.export(self.src, dst, ["r.json"])
        s.export(self.src, self.out, ["r.json"])
        with self.assertRaises(ValueError):
            s.export(self.src, self.out, ["r.json"])

    def test_recheck_both_schema_and_file_boundary(self):
        self.put("ok.json", self.good)
        s.export(self.src, self.out, ["ok.json"])
        public = self.out / "public"
        stray = public / "private.log"
        stray.write_text(self.mark)
        with self.assertRaises(ValueError):
            s.verify(public)
        stray.unlink()
        payload = public / "summary.json"
        payload.write_bytes(s.encode([dict(self.good, secret=self.mark)]))
        with self.assertRaises(ValueError):
            s.verify(public)
        (public / "manifest.json").write_bytes(s.encode({"summary.json":digest(payload)}))
        with self.assertRaises(ValueError):
            s.verify(public)

    def test_modified_original_aborts_promotion(self):
        f = self.put("ok.json", self.good)
        project = s.project
        def changed(*args, **kw):
            f.write_bytes(b"changed after inspection")
            return project(*args, **kw)
        with patch.object(s, "project", changed), self.assertRaises(ValueError):
            s.export(self.src, self.out, ["ok.json"])
        self.assertFalse(self.out.exists())

    def test_hard_links_are_not_originals(self):
        f = self.put("ok.json", self.good)
        os.link(f, self.src / "other")
        with self.assertRaises(ValueError):
            s.export(self.src, self.out, ["ok.json"])
