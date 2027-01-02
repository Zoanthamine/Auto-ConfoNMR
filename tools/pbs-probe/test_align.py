"""Offline fixtures for local alignment. No job, workflow or runtime hooks."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import align


class AlignTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.live = self.root / "live window"
        self.live.mkdir()
        self.out = self.root / "aligned.jsonl"
        self.events = self.root / "private events.jsonl"
        self.mapping = self.root / "aliases.json"
        self.args = ["--live", str(self.live), "--events", str(self.events), "--out", str(self.out)]
        self.frames = [dict(sample=i, time_unix_s=100 + 2*i, scan_s=.125,
                            interval_s=2 if i > 1 else None, processes=[dict(label="private")])
                       for i in range(1, 4)]
        self.capture()
        self.markers([102.5])

    def markers(self, stamps):
        self.events.write_bytes(b"".join((json.dumps(dict(time_unix_s=t, event="first_predict_before",
                                          pid=12345, path="/private")) + "\n").encode() for t in stamps))

    def capture(self, **changes):
        data = b"".join((json.dumps(r) + "\n").encode() for r in self.frames)
        (self.live/"live.jsonl").write_bytes(data)
        info = dict(schema="acn-field-result-1", mode="live", records=len(self.frames),
                    review_for_return=["field.json", "live.jsonl"], data_sha256=hashlib.sha256(data).hexdigest())
        info.update(changes)
        (self.live/"field.json").write_bytes(json.dumps(info).encode())

    def reject(self, *extra):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(align.main(self.args + list(extra)), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertNotIn("private", stderr.getvalue())
        self.assertFalse(self.out.exists())

    def test_isolated_cli_brackets_scans_without_copying_metadata(self):
        self.markers([100., 102., 102.0005, 102.5, 103., 103.95, 104.5, 107.])
        original = {p.name: p.read_bytes() for p in self.live.iterdir()}
        result = subprocess.run([sys.executable, "-I", "-B", str(Path(align.__file__).resolve()), *self.args],
                                cwd=self.root, capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), dict(schema="acn-boundary-alignment-1", events=8,
                         outside=2, overlap=3, between=3, order_only=0))
        self.assertFalse(result.stderr)
        self.assertEqual(original, {p.name: p.read_bytes() for p in self.live.iterdir()})
        if os.name == "posix":
            self.assertEqual(self.out.stat().st_mode & 0o077, 0)
        raw = self.out.read_text(encoding="ascii")
        self.assertNotRegex(raw, r"private|12345|time_unix_s|path|102\.5")
        rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual([r["index"] for r in rows], list(range(1, 9)))
        self.assertEqual([(r["left_sample"], r["right_sample"]) for r in rows],
                         [(None, None)]*3 + [(1, 2)]*2 + [(None, None), (2, 3), (None, None)])

    def test_site_operations_with_and_without_an_accurate_origin(self):
        labels = ["torch_import", "torch_threads", "torch_load", "omol_predict", "omol_release", "external_opt"]
        self.events.write_bytes(b"".join(
            (json.dumps(dict(t_rel_ms=t, candidate="A" if i < 5 else "B", operation=labels[i]))+"\n").encode()
            for i, t in enumerate([0, 35, 100, 400, 610, 750])))
        self.frames[1]["handoff"] = dict(events=[dict(time_unix_s=t) for t in (102.2, 102.6, 102.85)])
        self.capture()
        for origin in (None, "102100"):
            self.out = self.root / f"{origin}.jsonl"
            argv = self.args[:-1] + [str(self.out), "--relative"]
            if origin:
                argv.extend(("--origin-unix-ms", origin))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(align.main(argv), 0)
            rows = [json.loads(line) for line in self.out.read_bytes().splitlines()]
            self.assertEqual([r["event"] for r in rows], labels)
            self.assertEqual([r["candidate_group"] for r in rows], [1, 1, 1, 1, 1, 2])
            self.assertNotRegex(self.out.read_text(), r'"A"|"B"|candidate"|t_rel_ms|102\.\d')
            if not origin:
                self.assertTrue(all(r["status"] == "order_only" and r["left_sample"] is None for r in rows))
            else:
                self.assertEqual([r["status"] for r in rows],
                                 ["between", "between", "overlap", "between", "between", "overlap"])
                self.assertEqual((rows[3]["left_sample"], rows[3]["right_sample"]), (1, 2))
                self.assertEqual((rows[3]["left_handoff"], rows[3]["right_handoff"]), (1, 2))
                self.assertEqual((rows[4]["left_handoff"], rows[4]["right_handoff"]), (2, 3))

    def test_invalid_handoff_order_and_relative_domain(self):
        for stamps in ([102.3, 102.1], [100.1], [105.], [float("nan")]):
            self.frames[1]["handoff"] = dict(events=[dict(time_unix_s=t) for t in stamps])
            self.capture()
            self.reject()
        self.frames[1].pop("handoff")
        self.capture()
        for stamps in ([-1], [35, 0], [float("inf")]):
            self.events.write_bytes(b"".join(
                (json.dumps(dict(t_rel_ms=t, operation="external_opt"))+"\n").encode() for t in stamps))
            self.reject("--relative")

    def test_user_keys_and_explicit_aliases(self):
        labels = sorted(align.EVENTS)
        aliases = {f"private{i}": name for i, name in enumerate(labels)}
        self.mapping.write_text(json.dumps(aliases), encoding="utf8")
        self.events.write_text("".join(json.dumps(dict(t=103, tag=k))+"\n" for k in aliases), encoding="utf8")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(align.main(self.args + ["--time-key", "t", "--event-key", "tag",
                                                       "--event-map", str(self.mapping)]), 0)
        self.assertEqual([json.loads(s)["event"] for s in self.out.read_bytes().splitlines()], labels)
        self.assertNotIn(b"private", self.out.read_bytes())

    def test_invalid_manifest_and_tail_after_last_event(self):
        for changes in (dict(records=2), dict(records=True), dict(mode="pool"), dict(schema="other"),
                        dict(review_for_return=[]), dict(data_sha256="0"*64)):
            self.capture(**changes)
            self.reject()
        self.capture()
        with (self.live/"live.jsonl").open("ab") as dest:
            dest.write(b" ")
        self.reject()
        for changes in (dict(sample=2), dict(time_unix_s=104.), dict(interval_s=3),
                        dict(scan_s=3), dict(scan_s=float("nan")), dict(interval_s=None)):
            original = self.frames[-1]
            self.frames[-1] = dict(original, **changes)
            self.capture()
            self.reject()
            self.frames[-1] = original

    def test_ambiguous_or_invalid_events_are_never_freely_echoed(self):
        for stamps in ([], [102., 101.], [107., 106.], [True], [float("inf")], ["102.5"], [float("nan")]):
            self.markers(stamps)
            self.reject()
        for data in (b'{"event":"private","time_unix_s":103}',
                     b'{"event":"command_before","time_unix_s":103,"time_unix_s":104}',
                     b'{"event":"command_after","time_unix_s":103}' + b" " * 65536):
            self.events.write_bytes(data)
            self.reject()
        self.markers([102.5])
        for invalid in ({"first_predict_before": "command_after"}, {"private": "leaked"}):
            self.mapping.write_text(json.dumps(invalid), encoding="utf8")
            self.reject("--event-map", str(self.mapping))

    def test_no_overwrite_or_write_to_capture(self):
        self.reject("--out", str(self.live/"new"))
        self.assertFalse((self.live/"new").exists())
        original = self.events.read_bytes()
        self.reject("--out", str(self.events))
        self.assertEqual(original, self.events.read_bytes())

    def test_one_sample_never_brackets(self):
        self.frames = self.frames[:1]
        self.capture()
        self.markers([100., 102., 103.])
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(align.main(self.args), 0)
        self.assertEqual(json.loads(output.getvalue())["between"], 0)


if __name__ == "__main__":
    unittest.main()
