"""Offline tests of the data boundary, independent of molecule parsing."""

import io
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch
import warnings
import zipfile

import portable_archive as archive


MANIFEST = "studio_export.json"
DATA = {MANIFEST: "{}", "inputs/A.pdb": "A\r\n", "inputs/A.sdf": "A\n",
        "experiment.csv": "峰\n", "assignments.csv": "A,9;10\n"}


def bundle(*extra, prefix="", compression=zipfile.ZIP_STORED):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", compression=compression) as zf:
        for name, text in DATA.items():
            zf.writestr(prefix + name, text.encode("utf-8-sig"))
        for name, content in extra:
            zf.writestr(name, content)
    return raw.getvalue()


class ZipTests(unittest.TestCase):
    def test_root_and_prefixed_packages_return_only_data(self):
        # Invalid UTF-8 in unrelated members must not be decoded or restored.
        for prefix in ("", "demo/"):
            with self.subTest(prefix=prefix):
                raw = bundle((prefix + "inputs/", b""), (prefix + "cluster_bootstrap.sh", b"\xff"),
                             (prefix + "inputs/ignore.py", b"\xff"), prefix=prefix)
                self.assertEqual(archive.read_zip(raw), DATA)

    def test_invalid_paths_even_on_unread_entries(self):
        for name in ("../notes", "/notes", "dir/../notes", "C:/notes",
                     "dir/./notes", "dir//notes", "notes:stream", "notes.", "../"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                archive.read_zip(bundle((name, b"")))
        # Windows zipfile converts backslashes while writing. Supply identical
        # raw names on both platforms, including a name with a NUL suffix.
        raw = bundle(("dir/notes", b""))
        for stored in (b"dir\\notes", b"dir\x00notes"):
            with self.subTest(stored=stored), self.assertRaises(ValueError):
                archive.read_zip(raw.replace(b"dir/notes", stored))

    def test_ambiguous_member_names(self):
        for names in (("experiment.csv",), ("Experiment.csv",), ("INPUTS/A.pdb",),
                      ("café.txt", "cafe\u0301.txt"), ("inputs",), ("second/" + MANIFEST,)):
            with self.subTest(names=names), warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)  # Creating exact duplicates is deliberate.
                raw = bundle(*[(name, b"") for name in names])
                with self.assertRaises(ValueError):
                    archive.read_zip(raw)

    def test_non_regular_members(self):
        for kind in (stat.S_IFLNK, stat.S_IFIFO):
            info = zipfile.ZipInfo("notes")
            info.create_system = 3
            info.external_attr = (kind | 0o644) << 16
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                archive.read_zip(bundle((info, b"experiment.csv")))

    def test_limits_include_ignored_members_and_use_uncompressed_sizes(self):
        raw = bundle(("readme.txt", b"a" * 2048), compression=zipfile.ZIP_DEFLATED)
        for limit, size in (("MAX_ZIP_BYTES", len(raw) - 1), ("MAX_TOTAL_BYTES", 2048),
                            ("MAX_STRUCTURE_BYTES", 5)):
            with self.subTest(limit=limit), patch.object(archive, limit, size), self.assertRaises(ValueError):
                archive.read_zip(raw)

    def test_unreadable_archive_and_invalid_text(self):
        for raw in (b"not a zip", bundle(("inputs/B.sdf", b"\xff"))):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                archive.read_zip(raw)

    def test_data_outside_selected_root_cannot_shadow_package_members(self):
        with self.assertRaises(ValueError):
            archive.read_zip(bundle(("inputs/A.pdb", "other"), prefix="demo/"))


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "demo"
        (self.root / "inputs").mkdir(parents=True)
        self.manifest = self.root / "custom.json"
        for name, text in DATA.items():
            path = self.manifest if name == MANIFEST else self.root / name
            path.write_bytes(text.encode("utf-8-sig"))

    def test_explicit_manifest_and_unrelated_files(self):
        (self.root / "cluster_bootstrap.sh").write_bytes(b"\xff")
        (self.root / "inputs/ignore.py").write_bytes(b"\xff")
        self.assertEqual(archive.read_directory(self.manifest), DATA)

    def test_directory_limits(self):
        for limit in ("MAX_TOTAL_BYTES", "MAX_STRUCTURE_BYTES"):
            with self.subTest(limit=limit), patch.object(archive, limit, 5), self.assertRaises(ValueError):
                archive.read_directory(self.manifest)

    def test_directory_name_aliases(self):
        for alias in ("ｅxperiment.csv", "inputs/Ａ.pdb"):
            path = self.root / alias
            with self.subTest(alias=alias):
                path.write_bytes(b"")
                with self.assertRaises(ValueError):
                    archive.read_directory(self.manifest)
                path.unlink()

    def test_windows_reparse_points_are_rejected(self):
        # A real junction may need privileges. Model the metadata on both OSes.
        original = Path.lstat

        def lstat(path):
            meta = original(path)
            if path == self.root / "inputs":
                return Mock(st_mode=meta.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return meta

        with patch.object(Path, "lstat", lstat), self.assertRaises(ValueError):
            archive.read_directory(self.manifest)

    def test_directory_links_even_within_the_package(self):
        for path in (self.manifest, self.root / "inputs", self.root / "assignments.csv"):
            target = path.with_name("original-" + path.name)
            path.rename(target)
            try:
                path.symlink_to(target, target_is_directory=target.is_dir())
            except OSError as exc:
                if getattr(exc, "winerror", None) == 1314:
                    self.skipTest("Creating local symbolic links requires Windows developer mode or privilege")
                raise
            with self.subTest(name=path.name), self.assertRaises(ValueError):
                archive.read_directory(self.manifest)
            path.unlink()
            target.rename(path)
