"""Offline regression cases for log sampling and receipt-bound comparisons."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import probe


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.receipt = self.root / "receipt.json"

    def stage(self, tool):
        self.tool = tool
        self.cfg = dict(cores=8)
        if tool == "orca":
            self.inp, self.log = self.root/"job.inp", self.root/"job.log"
            self.inp.write_bytes(b"%pal nprocs 8 end\n")
            self.body = (b"Program Version 7.0.0\n****ORCA TERMINATED NORMALLY****\n"
                         b"TOTAL RUN TIME: 0 days 0 hours 0 minutes 2 seconds 0 msec\n")
        else:
            self.inp = self.root/("s.xyz" if tool == "xtb" else "input.xyz")
            self.log = self.root/"run.log"
            self.inp.write_bytes(b"1\nsample\nHe 0 0 0\n")
            if tool == "xtb":
                self.body = (b"xtb version 6.6.1\nomp threads : 8\ntotal:\n"
                             b"* wall-time: 0 d, 0 h, 0 min, 2 sec\nnormal termination of xtb\n")
            else:
                self.body = (b"Version 3.1.0\nCPUs / threads : 8\nWall Time Summary\n"
                             b"* wall-time: 0 d, 0 h, 0 min, 2 sec\nCREST terminated normally.\n")
        self.log.write_bytes(self.body)
        self.sign()

    def sign(self):
        data = dict(input_sha256=digest(self.inp))
        if self.tool == "orca":
            data.update(output_sha256=digest(self.log))
        else:
            data.update(argv=[self.tool, self.inp.name], wall_s=2.1, outputs={"run.log": digest(self.log)})
        self.receipt.write_text(json.dumps(data))
        return data

    def read(self):
        return probe.collect_call(self.root, self.root, self.log.name, self.tool, self.tool, self.cfg)

    def comparison(self, a, b):
        def snapshot(row):
            return dict(schema="acn-scan-1", config=self.cfg, candidates=[], calls=[row],
                        inventory=probe.summarize([row]))
        return probe.compare(snapshot(a), snapshot(b))["groups"][self.tool]

    def test_changed_log_kept_in_inventory_but_not_exact_pairs(self):
        for tool in ("xtb", "orca", "crest"):
            with self.subTest(tool=tool):
                self.stage(tool)
                first = self.read()
                self.assertEqual(first["log_verification"], "verified")
                self.assertEqual(first["input_verification"], "verified")
                if tool != "orca":
                    self.assertEqual(first["receipt_wall_s"], 2.1)
                self.log.write_bytes(self.body.replace(b" 2 sec", b" 16 sec"))
                changed = self.read()
                self.assertEqual(changed["log_verification"], "conflict")
                self.assertTrue(changed["log_conflict"])
                self.assertNotIn("case", changed)
                self.assertNotIn("receipt_wall_s", changed)
                group = probe.summarize([changed])[tool]
                self.assertEqual(group["log_conflicts"], 1)
                self.assertEqual(group["engine_s"]["total"], 16)
                diff = self.comparison(first, changed)
                self.assertEqual(diff["matched_cases"], 0)
                self.assertIsNone(diff["median_matched_ratio"])
                self.sign()
                fresh = self.comparison(first, self.read())
                if tool == "crest":
                    self.assertEqual(fresh["matched_cases"], 0)
                else:
                    self.assertEqual(fresh["matched_cases"], 1)
                    self.assertEqual(fresh["median_matched_ratio"], 8)

    def test_missing_or_partial_receipt_and_legacy_scan(self):
        for tool in ("xtb", "orca"):
            with self.subTest(tool=tool):
                self.stage(tool)
                valid = self.read()
                old = dict(valid)
                del old["log_verification"], old["input_verification"]
                self.assertEqual(self.comparison(valid, old)["matched_cases"], 0)
                self.assertEqual(self.comparison(old, old)["matched_cases"], 0)
                for key in ("input_sha256", "output_sha256" if tool == "orca" else "outputs"):
                    data = self.sign()
                    del data[key]
                    self.receipt.write_text(json.dumps(data))
                    row = self.read()
                    self.assertNotIn("receipt_wall_s", row)
                    self.assertEqual(self.comparison(valid, row)["matched_cases"], 0)
                self.receipt.unlink()
                unverified = self.read()
                self.assertEqual(unverified["log_verification"], "unverified")
                self.assertEqual(probe.summarize([unverified])[tool]["log_unverified"], 1)
                self.assertEqual(self.comparison(valid, unverified)["matched_cases"], 0)

    def test_input_conflict_and_actual_orca_input(self):
        self.stage("orca")
        original = self.read()
        self.inp.write_bytes(b"%pal nprocs 8 end\n! B97-3c Freq\n")
        changed = self.read()
        self.assertTrue(changed["input_conflict"])
        self.assertEqual(self.comparison(original, changed)["matched_cases"], 0)
        data = json.loads(self.receipt.read_bytes())
        data["actual_input_sha256"] = digest(self.inp)
        self.receipt.write_text(json.dumps(data))
        self.assertEqual(self.read()["input_verification"], "verified")

    def test_skipped_middle_is_hashed(self):
        self.stage("xtb")
        self.log.write_bytes(b" " * (2 * 1024 * 1024) + b"\n" + self.body)
        self.sign()
        first = self.read()
        self.assertEqual(first["log_verification"], "verified")
        with self.log.open("r+b") as stream:
            stream.seek(70000)
            stream.write(b"X")
        changed = self.read()
        self.assertEqual(changed["log_verification"], "conflict")
        self.assertNotIn("receipt_wall_s", changed)

    def test_log_replacement_during_read(self):
        self.stage("xtb")
        original = probe._stamp
        seen = []

        def stamp(path):
            if path == self.log:
                if seen:
                    self.log.write_bytes(self.body + b"writing")
                seen.append(True)
            return original(path)

        with patch.object(probe, "_stamp", stamp):
            row = self.read()
        self.assertEqual(row["log_verification"], "unstable")
        self.assertNotIn("receipt_wall_s", row)
        self.assertNotIn("case", row)

    def test_contiguous_windows_and_real_gap(self):
        path = self.root/"boundary.log"
        n = 64 * 1024
        for tool, marker in (("xtb", b"normal termination of xtb"), ("orca", b"ORCA TERMINATED NORMALLY")):
            with self.subTest(tool=tool):
                data = b" " * (n-10) + marker
                for content in (data, data.ljust(n*2)):
                    path.write_bytes(content)
                    text = probe.sample_text(path)
                    self.assertEqual(text.encode(), content)
                    self.assertTrue(probe.parse_log(text, tool)["normal"])
                # A missing middle must never join unrelated bytes into a marker.
                path.write_bytes(data[:n] + b"!" + data[n:].ljust(n))
                self.assertFalse(probe.parse_log(probe.sample_text(path), tool)["normal"])
        for size in (0, n-1, n, n+1, 2*n):
            path.write_bytes(b"A"*size)
            self.assertEqual(probe.sample_text(path), "A"*size)
