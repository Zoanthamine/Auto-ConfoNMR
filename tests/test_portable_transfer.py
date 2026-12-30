"""B46. A portable data import must not carry the sender's local state."""

import base64
import csv
import hashlib
import io
import json
from unittest.mock import patch
import unittest
import zipfile

from portable_archive import read_zip
from studio_cases import case_zip
from studio_export import STUDIO_EXPORT_OPTIONS
import web_studio as studio


def receive(raw):
    return studio.api_import_export({"zip_base64": base64.b64encode(raw).decode("ascii")})


def data_view(raw):
    """Compare the restored meaning, including lossless table text and the authoritative SDF."""
    files = read_zip(raw, strict_transfer=True)
    imported = receive(raw)
    manifest = imported["manifest"]

    def rows(name):
        return list(csv.DictReader(io.StringIO(files[name]))) if name in files else []

    return {
        "ids": [item["id"] for item in imported["candidates"]],
        "methods": imported["effective_methods"],
        "solvent": manifest["solvent"],
        "charge": manifest["charge"],
        "multiplicity": manifest["multiplicity"],
        "status": imported["assignment_status"],
        "peaks": rows("experiment.csv"),
        "assignments": rows("assignments.csv"),
        "sdf": {name: hashlib.sha256(body.encode()).hexdigest()
                for name, body in files.items() if name.endswith(".sdf")},
    }


def reexport(raw):
    imported = receive(raw)
    manifest = imported["manifest"]
    options = {name: manifest[name] for name in STUDIO_EXPORT_OPTIONS if name in manifest}
    options["nmr_methods"] = imported["effective_methods"]
    candidates = [{key: item["variant"][key] for key in ("id", "pdb_text", "sdf_text")}
                  for item in imported["candidates"]]
    return studio.api_export_zip(dict(options, candidates=candidates,
                                      experiment_rows=(manifest["experiment"] or {}).get("rows", []),
                                      assignment_rows=imported["assignment_rows"]))["bytes"]


class TransferTests(unittest.TestCase):
    def test_clean_reexport_keeps_full_signal_text_and_candidate_specific_locks(self):
        for case, expected in (("zero", (0, 0)), ("merged", (7, 14)), ("split", (8, 16))):
            with self.subTest(case=case):
                original = case_zip(case)
                view = data_view(original)
                self.assertEqual(view["ids"], ["A", "B"])
                self.assertEqual(view["methods"], ["NMR_fast", "NMR_acc"])
                self.assertEqual((len(view["peaks"]), len(view["assignments"])), expected)
                if case == "merged":
                    self.assertEqual([(row["candidate"], row["atoms"]) for row in view["assignments"]
                                      if row["signal"] == "H2"], [("A", "9;10"), ("B", "9;10")])
                if case == "split":
                    self.assertEqual([(r["candidate"], r["signal"], r["atoms"], r["ch2_lock"])
                                      for r in view["assignments"] if r["signal"] in ("Ha", "Hb")],
                                     [("A", "Ha", "9", "true"), ("A", "Hb", "10", "true"),
                                      ("B", "Ha", "15", ""), ("B", "Hb", "14", "")])
                    self.assertEqual(next(r["ppm"] for r in view["peaks"] if r["signal"] == "Ha"),
                                     "1.400000000000000123")
                exported = reexport(original)
                self.assertEqual(data_view(exported), view)
                self.assertEqual(data_view(reexport(exported)), view)

    def test_only_portable_data_members_are_opened_or_forwarded(self):
        original = case_zip("merged")
        data = read_zip(original)
        with zipfile.ZipFile(io.BytesIO(original)) as archive:
            prefix = archive.namelist()[0].split("/")[0] + "/"
        # Unrelated local state is synthetic. Nothing here is a usable site or ledger.
        extras = ("state/station.json", "private/policy.json", "ledger.sqlite", "notes.sh")
        expanded = io.BytesIO(original)
        with zipfile.ZipFile(expanded, "a") as archive:
            for name in extras:
                archive.writestr(prefix + name, b"sender-only")
        opened = []
        real_open = zipfile.ZipFile.open

        def open_data(archive, member, mode="r", *args, **kwargs):
            if mode == "r":
                opened.append(member.filename if isinstance(member, zipfile.ZipInfo) else member)
            return real_open(archive, member, mode, *args, **kwargs)

        with patch.object(zipfile.ZipFile, "open", open_data), patch("subprocess.Popen") as launch:
            restored = receive(expanded.getvalue())
            launch.assert_not_called()
        self.assertCountEqual(opened, [prefix + name for name in data])
        self.assertNotIn("sender-only", json.dumps(restored))
        result = reexport(expanded.getvalue())
        self.assertEqual(data_view(result), data_view(original))
        with zipfile.ZipFile(io.BytesIO(result)) as archive:
            self.assertFalse(set(extras) & {name.split("/", 1)[1] for name in archive.namelist()})
            self.assertTrue(all(b"sender-only" not in archive.read(name) for name in archive.namelist()))
