"""The build stage is separate from opening an isolated, private modelling window."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from desktop_bootstrap import checked, library_path, prepare
from desktop_host import approved, route_local, save_export


class DesktopPackage(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_user_interpreter_and_changed_payload_rejected(self):
        with self.assertRaises(RuntimeError):
            prepare()
        name = self.directory / "x"
        name.write_bytes(b"image")
        pin = hashlib.sha256(name.read_bytes()).hexdigest()
        checked(name, pin)
        name.write_bytes(b"IMAGE")
        with self.assertRaises(ValueError):
            checked(name, pin)

    def test_graphics_fallback_only_after_missing_and_recheck(self):
        ok = Mock(stdout="  libX.so => /lib/libX.so")
        missing = Mock(stdout="  libX.so => not found")
        probe = Mock(return_value=ok)
        self.assertIsNone(library_path("browser", self.directory, probe))
        self.assertNotIn("LD_LIBRARY_PATH", probe.call_args.kwargs["env"])
        with self.assertRaises(RuntimeError):
            library_path("browser", self.directory, Mock(return_value=missing))
        (self.directory/"libX.so").touch()
        with self.assertRaises(RuntimeError):
            library_path("browser", self.directory, Mock(return_value=missing))
        probe = Mock(side_effect=[missing, ok])
        self.assertEqual(library_path("browser", self.directory, probe), str(self.directory))
        self.assertEqual(probe.call_args.kwargs["env"]["LD_LIBRARY_PATH"], str(self.directory))

    def test_window_route_counts_aborted_http_types_without_recording_urls(self):
        origin = "http://127.0.0.1:1241"
        blocked = []
        for url, kind, local in [(origin + "/wizard", "document", True),
                                 (origin + "0/image", "image", False),
                                 ("https://example.invalid/sample.js?private=yes", "script", False),
                                 ("file:///example", "document", False)]:
            route = Mock(request=Mock(url=url, resource_type=kind))
            route_local(route, origin, blocked.append)
            self.assertEqual((route.continue_.call_count, route.abort.call_count),
                             (1, 0) if local else (0, 1))
        self.assertEqual(blocked, ["image", "script"])
        broken = Mock(request=Mock(url="https://example.invalid/", resource_type="image"))
        broken.abort.side_effect = RuntimeError("window closed")
        with self.assertRaises(RuntimeError):
            route_local(broken, origin, blocked.append)
        self.assertEqual(blocked, ["image", "script"])

    def test_download_cannot_choose_directory_or_replace_an_old_export(self):
        payload = self.directory / "x"
        payload.write_bytes(b"sample")
        download = Mock(suggested_filename="../x.zip")
        download.path.return_value = payload
        folder = self.directory / "saved"
        a, b = [save_export(download, folder) for _ in range(2)]
        self.assertNotEqual(a, b)
        self.assertEqual(a.parent, folder)
        self.assertEqual(b.read_bytes(), b"sample")
        download.suggested_filename = "x.cmd"
        self.assertEqual(save_export(download, folder).suffix, ".bin")

    @patch("desktop_host.identity", return_value="owner")
    def test_no_iframe_stale_or_owner_switch(self, identify):
        origin = "http://127.0.0.1:1234"
        page = Mock(url=origin+"/", main_frame=Mock(url=origin+"/"))
        source = dict(page=page, frame=page.main_frame)
        def allow(data=source, target="local"):
            return approved(data, page, origin, "owner", target)
        self.assertTrue(allow())
        self.assertFalse(allow(dict(source, frame=Mock())))
        self.assertFalse(allow(dict(source, page=Mock())))
        self.assertFalse(allow(target="submit"))
        identify.return_value = "other"
        self.assertFalse(allow())
        identify.return_value = "owner"
        page.url += "viewer"
        self.assertFalse(allow())
