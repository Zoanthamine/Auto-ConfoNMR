"""Exercise regular stdout and I/O counters with artificial files only."""
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import driver_log as log


CWD = "/private/Secret_A/conformers/c0012/"
GOOD = b"GEOMETRY OPTIMIZATION CYCLE 3\n"
MARKER = dict(event="geometry_cycle", cycle=3)


class LogTests(unittest.TestCase):
    def setUp(self):
        self.reader = log.DriverLog()
        self.data, self.inode, self.counts = b"", 42, None

        @contextmanager
        def opened(*args):
            info = SimpleNamespace(st_dev=91, st_ino=self.inode, st_size=len(self.data))
            with io.BytesIO(self.data) as stream:
                yield stream, info

        for mock in (patch.object(log, "_open_log", opened),
                     patch.object(log, "_device", lambda dev: self.counts)):
            mock.start()
            self.addCleanup(mock.stop)

    def sample(self, seq=1):
        row = self.reader.sample(14, CWD + "opt1", seq, 33247)
        self.assertEqual(row["process_seq"], seq)
        self.assertNotRegex(json.dumps(row), r"private|Secret|33247|0012|st_ino|st_dev")
        return row

    def test_known_names_only(self):
        for stage, name in (("opt1", "job.log"), ("opt2", "Orca_opt_Secret_A_C0012_A02.log"),
                            ("freq", "Orca_freq_Secret_A_C0012.log"),
                            ("rescue_freq", "Orca_freq_Secret_A_C0012.log"),
                            ("rescue_sp", "Orca_sp_Secret_A_C0012.log"),
                            ("nmrNMR_fast", "nmr.log"), ("nmrNMR_acc", "nmr.log")):
            folder = CWD + stage
            self.assertEqual(log._log_name(folder, folder + "/" + name), name)
        for stage, name in (("opt1", "Orca_opt_Secret_A_C0012_A02.log"),
                            ("freq", "Orca_freq_Secret_B_C0012.log"),
                            ("freq", "Orca_freq_Secret_A_C0002.log"),
                            ("freq", "job.log (deleted)"), ("nmrNMR_fast", "job.log"),
                            ("other", "job.log"), ("opt1", "../job.log"),
                            ("opt1", "not.log"), ("freq", "pipe:[117]")):
            with self.assertRaises(ValueError):
                log._log_name(CWD + stage, CWD + stage + "/" + name)

    def test_history_then_incremental_and_partial_lines(self):
        self.data = b"Secret\n" + GOOD + b"SCF CONVERGED"
        first = self.sample()
        self.assertEqual((first["status"], first["events"]), ("baseline", [MARKER]))
        self.assertEqual(self.sample()["bytes_read"], 0)
        piece = b" AFTER 6 CYCLES\n"
        self.data += piece
        second = self.sample()
        self.assertEqual((second["status"], second["bytes_read"]), ("append", len(piece)))
        self.assertEqual(second["events"], [dict(event="scf_converged", cycles=6)])
        self.assertFalse(self.sample()["events"])

    def test_history_and_append_both_bounded(self):
        # The start of the retained tail could be the suffix of a longer line.
        tail = (GOOD * 2).ljust(16384, b"x")
        for seq, status in ((1, "baseline"), (1, "gap"), (2, "baseline")):
            self.data += b"prefix" + tail
            row = self.sample(seq)
            self.assertEqual((row["status"], row["events"]), (status, [MARKER]))
            self.assertEqual(row["bytes_read"], 16384)
            self.assertEqual(row["skipped_bytes"], len(self.data) - 16384 if seq == 2 else 6)

    def test_inode_change_truncation_driver_replacement_and_denial(self):
        self.data = b"SCF CONVERGED"
        self.sample()
        self.inode += 1
        self.data = b" AFTER 5 CYCLES\n"
        row = self.sample()
        self.assertEqual((row["status"], row["events"]), ("gap", []))
        self.data = b""
        self.assertEqual(self.sample()["status"], "gap")
        self.data = GOOD
        self.assertEqual(self.sample(2)["status"], "baseline")
        with patch.object(log, "_open_log", side_effect=PermissionError("/private/Secret")):
            self.assertEqual(self.sample(2)["status"], "unavailable")
        self.assertEqual(self.sample(2)["status"], "baseline")

    def test_device_reset_and_missing(self):
        for n, expected in ((1, None), (2, 1), (0, None), (None, None), (3, None), (3, 0)):
            self.counts = None if n is None else dict(read_ios=n, read_ms=5, write_ios=3, write_ms=2)
            delta = self.sample()["device_delta"]
            self.assertEqual(delta, None if expected is None else
                             dict(read_ios=expected, read_ms=0, write_ios=0, write_ms=0))
        self.assertIsNone(self.sample(2)["device_delta"])


class DeviceTests(unittest.TestCase):
    def test_stat_columns_and_partial_reads(self):
        with patch.object(os, "major", return_value=9, create=True), \
                patch.object(os, "minor", return_value=8, create=True):
            for content in (b"1 2 3 4", b"1 2 3 4 -5 6 7 8 9 10 11", b"x" * 10000):
                with patch("builtins.open", return_value=io.BytesIO(content)):
                    self.assertIsNone(log._device(1))
            with patch("builtins.open", side_effect=PermissionError):
                self.assertIsNone(log._device(1))
            with patch("builtins.open", return_value=io.BytesIO(b"1 2 3 4 5 6 7 8 9 10 11 12")) as source:
                self.assertEqual(log._device(1), dict(read_ios=1, read_ms=4, write_ios=5, write_ms=8))
                source.assert_called_once_with("/sys/dev/block/9:8/stat", "rb")


@unittest.skipUnless(sys.platform == "linux", "Linux procfd capabilities")
class DescriptorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.cwd = root / "Secret_A/conformers/c0012/freq"
        self.cwd.mkdir(parents=True)
        self.path = self.cwd / "job.log"
        self.path.write_bytes(GOOD)
        (root / "fd").mkdir()
        self.out = root / "fd/1"
        self.out.symlink_to(self.path)
        (root / "cwd").symlink_to(self.cwd)
        self.directory = os.open(str(root), os.O_DIRECTORY | os.O_RDONLY)
        self.addCleanup(os.close, self.directory)
        self.reader = log.DriverLog()

    def sample(self, uid=None):
        with patch.object(log, "_device", return_value=None):
            return self.reader.sample(self.directory, str(self.cwd), 1, os.getuid() if uid is None else uid)

    def test_real_procfd_keeps_writer_offset_and_pins_existing_inode(self):
        # The synthetic driver waits on stdin. Its stdout is an ordinary file
        # with our own known offset. Never inspect an unrelated process.
        with self.path.open("wb", buffering=0) as out:
            with subprocess.Popen([sys.executable, "-I", "-B", "-c", "input()"], cwd=self.cwd,
                                  stdin=subprocess.PIPE, stdout=out, stderr=out) as driver:
                directory = os.open(f"/proc/{driver.pid}", os.O_DIRECTORY | os.O_RDONLY)
                try:
                    out.write(GOOD)
                    with patch.object(log, "_device", return_value=None):
                        row = self.reader.sample(directory, str(self.cwd), 4, os.getuid())
                        self.assertEqual(row["events"], [MARKER])
                        self.assertEqual(out.tell(), len(GOOD))
                        self.path.rename(self.cwd / "archived")
                        self.path.write_bytes(GOOD)
                        row = self.reader.sample(directory, str(self.cwd), 4, os.getuid())
                        self.assertEqual(row["status"], "unavailable")
                finally:
                    os.close(directory)
                    driver.communicate(b"\n", timeout=10)

    def test_pinned_regular_file_and_rejections(self):
        self.assertEqual(self.sample()["events"], [MARKER])
        self.assertEqual(self.sample(os.getuid() + 1)["status"], "unavailable")
        linked = self.cwd / "link"
        os.link(self.path, linked)
        self.assertEqual(self.sample()["status"], "unavailable")
        self.path.unlink()
        self.path.symlink_to(linked)
        self.assertEqual(self.sample()["status"], "unavailable")
        self.path.unlink()
        os.mkfifo(self.path)
        with patch.object(os, "fdopen", side_effect=AssertionError("FIFO accessed")):
            self.assertEqual(self.sample()["status"], "unavailable")
        self.out.unlink()
        self.out.symlink_to("pipe:[34]")
        with patch.object(os, "open", side_effect=AssertionError("pipe accessed")):
            self.assertEqual(self.sample()["status"], "unavailable")
