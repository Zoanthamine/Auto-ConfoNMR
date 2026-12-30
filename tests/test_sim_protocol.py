"""Offline S02 protocol controls. No SSH dependencies, child process or network."""
import os
import unittest
from unittest.mock import patch

from simlab.transport import Boundary, HOST, dependency_dir, workspace


class Protocol(unittest.TestCase):
    def test_no_fallback_when_wheels_are_missing(self):
        with patch("simlab.transport.find_spec", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "untested"):
                dependency_dir()

    def test_omitted_observations_or_admission_invalidate_measurement(self):
        guard = Boundary()
        guard.port = 36100
        guard("transport.check", (guard,))
        guard("socket.connect", (None, (HOST, 36100)))
        with self.assertRaises(RuntimeError):
            guard.report()
        guard("transport.check", (guard,))
        self.assertEqual(guard.report()["loopback"], 1)
        guard("site.stub.accept", ())
        self.assertEqual(guard.accepted, 1)
        with self.assertRaises(RuntimeError):
            guard.report()

    def test_disallowed_operations_are_sticky_even_if_caught(self):
        # Synthetic CPython audit events. No real socket, scheduler, profile or command.
        for event, args in [
            ("socket.bind", (None, ("0.0.0.0", 0))),
            ("socket.connect", (None, ("other.invalid", 36100))),
            ("socket.connect", (None, (HOST, 36101))),
            ("socket.getaddrinfo", ("other.invalid", 36100)),
            ("socket.gethostbyaddr", ("other.invalid",)),
            ("subprocess.Popen", ("qsub",)), ("os.system", ("orca",)),
            ("sqlite3.connect", ("scheduler.db",)), ("open", ("/dummy/.ssh/config",)),
        ]:
            guard = Boundary()
            guard.port = 36100
            guard("transport.check", (guard,))
            guard("socket.connect", (None, (HOST, 36100)))
            with self.subTest(event=event), self.assertRaises(PermissionError):
                guard(event, args)
            guard("transport.check", (guard,))
            with self.assertRaises(RuntimeError):
                guard.report()

    def test_interrupt_unwinds_owned_files_only(self):
        with self.assertRaises(InterruptedError):
            with workspace() as lab:
                marker = lab.root / "stage"
                marker.touch()
                lab.remember(marker)
                raise InterruptedError()
        self.assertTrue(lab.removed)
        self.assertFalse(lab.root.exists())

    def test_replacement_or_extra_file_is_retained_for_review(self):
        with workspace() as lab:
            marker = lab.root / "owned"
            marker.touch()
            lab.remember(marker)
            extra = lab.root / "unknown"
            extra.write_bytes(b"other")
            with self.assertRaisesRegex(RuntimeError, "ownership review"):
                lab.cleanup()
            self.assertTrue(marker.exists())
            self.assertEqual(extra.read_bytes(), b"other")
            extra.unlink()
            saved = lab.root.with_name(lab.root.name + ".saved")
            lab.root.rename(saved)
            lab.root.mkdir()
            try:
                with self.assertRaisesRegex(RuntimeError, "ownership review"):
                    lab.cleanup()
                self.assertTrue(lab.root.is_dir())
                self.assertTrue((saved / "owned").exists())
            finally:
                lab.root.rmdir()
                saved.rename(lab.root)

    def test_recreation_does_not_recycle_ownership(self):
        with self.assertRaisesRegex(RuntimeError, "ownership review"):
            with workspace() as lab:
                marker = lab.root / "owned"
                marker.touch()
                lab.remember(marker)
                if not hasattr(os, "O_PATH"):
                    # Portable branch exercises replacement with the old object still live.
                    retired = lab.root / "retired"
                    retired.hardlink_to(marker)
                    lab.remember(retired)
                marker.unlink()
                marker.write_bytes(b"replacement")
        try:
            self.assertEqual(marker.read_bytes(), b"replacement")
        finally:
            marker.unlink()
            if not hasattr(os, "O_PATH"):
                retired.unlink()
            lab.root.rmdir()
