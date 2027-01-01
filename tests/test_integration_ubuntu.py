"""Exercise the Ubuntu installer handoff with a synthetic kit and a private dpkg stub."""
from hashlib import sha256
import importlib.util
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1] / "packaging/ubuntu"


class UbuntuInstallerTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("ubuntu_builder", HERE / "build.py")
        self.builder = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", list(sys.path)):
            spec.loader.exec_module(self.builder)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.kit = self.root / "kit.tar.gz"
        self.kit.write_bytes(b"test kit")
        self.output = self.root / "Desktop.test.deb"
        self.guide = self.root / "Desktop.test.5.0.0~rc2+internal19.install.txt"

        def unpack(archive, pin, image):
            image.mkdir(parents=True)
            return {"version": "5.0.0-rc2", "commit": "a" * 40}

        self.builder.sys = SimpleNamespace(platform="linux")
        self.builder.platform = SimpleNamespace(machine=lambda: "x86_64")
        self.verify_kit = self.builder.unpack
        self.builder.unpack = unpack
        self.enterContext(patch.object(self.builder.os, "getuid", return_value=1000, create=True))
        self.dpkg = self.enterContext(patch.object(self.builder.subprocess, "run", side_effect=self.pack))

    def pack(self, args, **kwargs):
        self.assertEqual(args[0], "/usr/bin/dpkg-deb")
        self.assertEqual(args[-3], "--build")
        stage, result = args[-2:]
        self.assertFalse(list(stage.rglob("*.txt")))
        self.control = (stage / "DEBIAN/control").read_text("utf8")
        result.write_bytes(b"synthetic deb")

    def build(self):
        return self.builder.build(self.kit, "b" * 64, self.output, 19)

    def test_versioned_bilingual_guide_matches_control_and_receipt(self):
        receipt = self.build()
        self.dpkg.assert_called_once()
        self.assertFalse(receipt["production_release"])
        self.assertEqual(receipt["install_guide"], self.guide.name)
        self.assertEqual(receipt["install_guide_sha256"], sha256(self.guide.read_bytes()).hexdigest())
        self.assertEqual(receipt["sha256"], sha256(b"synthetic deb").hexdigest())
        self.assertEqual(self.output.read_bytes(), b"synthetic deb")
        text = self.guide.read_text("utf8")
        self.assertIn(receipt["version"], text)
        self.assertIn(receipt["sha256"], text)
        self.assertIn(self.control[self.control.index("Depends:"):self.control.index("Description:")], text)
        self.assertNotIn(str(self.root), text)
        self.assertIn("Ubuntu 22.04", text)
        zh, en = text.split("Before installation")
        for section, labels in [(zh, ["下载慢或受限", "离线", "证书", "空间", "管理员", "间接依赖"]),
                                (en, ["Slow or blocked", "Offline", "Certificate", "space",
                                      "administrator", "indirect dependencies"])]:
            for phrase in [*labels, "sources.json", "APT", "confonmr-internal"]:
                self.assertIn(phrase, section)

    def test_existing_output_or_guide_blocks_both(self):
        for old, other in [(self.output, self.guide), (self.guide, self.output)]:
            with self.subTest(name=old.name):
                old.write_bytes(b"keep")
                with self.assertRaises(ValueError):
                    self.build()
                self.assertEqual(old.read_bytes(), b"keep")
                self.assertFalse(other.exists())
                self.dpkg.assert_not_called()
                old.unlink()

    def test_collision_after_preflight_preserves_the_other_writer(self):
        for old, other in [(self.output, self.guide), (self.guide, self.output)]:
            with self.subTest(name=old.name):
                def race(args, **kwargs):
                    self.pack(args, **kwargs)
                    old.write_bytes(b"other writer")

                self.dpkg.side_effect = race
                with self.assertRaises(FileExistsError):
                    self.build()
                self.assertEqual(old.read_bytes(), b"other writer")
                self.assertFalse(other.exists())
                old.unlink()

    def test_failed_copy_does_not_leave_an_incomplete_pair(self):
        original = self.builder.digest
        for corrupt, label in [(self.output, "Deb"), (self.guide, "Guide")]:
            with self.subTest(member=label):
                self.builder.digest = lambda path: "0" * 64 if path == corrupt else original(path)
                with self.assertRaisesRegex(ValueError, f"{label} transfer incomplete"):
                    self.build()
                self.assertEqual(list(self.root.iterdir()), [self.kit])

    def test_invalid_or_incomplete_input_never_publishes_a_guide(self):
        self.builder.unpack = self.verify_kit
        with self.assertRaisesRegex(ValueError, "Wrong Ubuntu kit digest"):
            self.build()
        self.dpkg.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [self.kit])
