"""T30. Inspect the actual process boundary, without Windows or a distribution."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import wsl_channel as client
from resource_budget import plan_budget
from site_probes import fingerprint
from wsl_protocol import ChannelError, Target, decode, encode, packet, unpack


ROOT = "/home/alice/" + "long/" * 60 + "实验 & $(false) ' %"
TARGET = Target("Ubuntu-24.04", "alice", 1000, ROOT + "/bin/python",
                ROOT + "/wsl_entry.py", "lab")
COST = dict(work=200, scratch=300, output=400)
OPTIONS = dict(limits=dict(affinity_cores=2, available_bytes=2**33, reserve_bytes=0),
               request=dict(cores=1, memory_bytes=2**32, orca_maxcore_mb=1000))
FILES = {"studio_export.json": '{"label":"中文 & $(touch bad) %PATH%"}\r\n',
         "inputs/A.pdb": "中文\r\n"}
PLAN = "a" * 64


class Process:
    def __init__(self):
        self.calls = []
        self.requests = []
        self.running = self.installed = True
        self.uid = "1000"
        self.missing = self.fail = None

    def __call__(self, args, **kw):
        self.calls.append((args, kw))
        status, data = 0, b""
        if "--list" in args:
            if self.running if "--running" in args else self.installed:
                data = "Ubuntu-24.04\r\n".encode("utf-16-le")
        else:
            cmd = args[args.index("--exec") + 1:]
            if cmd[0] == "/usr/bin/id":
                data = (self.uid if "-u" in cmd else "alice").encode() + b"\n"
            elif cmd[0] == "/usr/bin/test":
                status = int(cmd[-1] == self.missing)
            elif cmd[0] == "/usr/bin/wslpath":
                status = 1
            else:
                msg = json.loads(kw["input"])
                self.requests.append(msg)
                action = msg["action"]
                result = {"volumes": dict(roles=dict(work="dev", scratch="dev"),
                                          volumes={"dev": dict(required_bytes=500, free_bytes=501)})}
                if action == "hello":
                    result = dict(target=msg["target"], work_root="/work")
                if action in ("preview", "create"):
                    result.update(sha256=msg["body"]["data"]["sha256"])
                    result["live"] = dict(OPTIONS["limits"])
                    if action == "preview":
                        plan = dict(version=1, input_sha256=result["sha256"], budget=plan_budget(**OPTIONS),
                                    site_fingerprint="c"*64, changes=[], config={})
                        result["plan"] = dict(plan, plan_id=fingerprint(plan))
                    else:
                        receipt = dict(schema_version=1, plan_id=PLAN, backend="local", root="/work/p1",
                                       site="lab", site_fingerprint="c"*64, status="unverified", tools={},
                                       files={"inputs/A.pdb": result["sha256"]["inputs/A.pdb"],
                                              "plan.json": "b"*64, "job.json": "d"*64})
                        result["receipt"] = dict(receipt, freeze_id=fingerprint(receipt))
                reply = dict(version=1, action=action, id=msg["id"], result=result)
                if self.fail:
                    return self.fail(action, reply)
                data = encode(reply)
        return subprocess.CompletedProcess(args, status, data, b"private diagnostic")


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.manifest = self.root / "studio_export.json"
        (self.root / "inputs").mkdir()
        for name, data in FILES.items():
            (self.root / name).write_bytes(data.encode())
        self.process = Process()
        self.enterContext(patch.dict(os.environ, {"WSLENV": "SECRET/u", "SECRET": "secret",
                                                  "PYTHONPATH": "evil", "PBS_JOBID": "7"}))
        self.enterContext(patch("subprocess.run", side_effect=self.process))
        self.enterContext(patch.object(client, "_launcher", return_value=r"C:\Windows\System32\wsl.exe"))
        self.enterContext(patch.object(client, "windows_volumes", return_value={}))
        self.channel = client.Channel(TARGET, self.root, COST)

    def error(self, code, fn, *args, **kwargs):
        with self.assertRaises(ChannelError) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn("private diagnostic", str(caught.exception))

    def test_fixed_argv_clean_environment_and_copy(self):
        result = self.channel.preview(self.manifest, **OPTIONS)
        self.assertEqual(result["transfer"], "stdin")
        self.assertEqual(result["sha256"], packet(FILES)["sha256"])
        self.assertEqual([m["action"] for m in self.process.requests], ["hello", "preview"])
        self.assertNotIn("data", self.process.requests[0]["body"])
        self.assertEqual(unpack(self.process.requests[1]["body"]["data"]), FILES)
        for args, kw in self.process.calls:
            self.assertIsInstance(args, list)
            self.assertEqual(args[0], r"C:\Windows\System32\wsl.exe")
            self.assertFalse(kw.get("shell"))
            self.assertGreater(kw["timeout"], 0)
            self.assertFalse(set(kw["env"]) & {"WSLENV", "SECRET", "PYTHONPATH", "PBS_JOBID"})
            self.assertNotIn(str(self.manifest), args)
            self.assertNotIn("touch bad", str(args))
            if "--exec" in args:
                self.assertEqual(args[1:8], ["--distribution", TARGET.distro, "--user", TARGET.user,
                                            "--cd", "/", "--exec"])
                if TARGET.entry == args[-1] and TARGET.python in args:
                    self.assertEqual(args[8:], [TARGET.python, "-I", "-B", "-X", "utf8", TARGET.entry])

    def test_unknown_distribution_never_falls_back(self):
        self.process.installed = False
        self.error("distribution_missing", self.channel.probe)
        self.assertFalse(any("--exec" in a for a, _ in self.process.calls))

    def test_linked_manifest_table_and_structure_rejected_before_open(self):
        for name in ("studio_export.json", "experiment.csv", "inputs/A.pdb"):
            with self.subTest(name=name):
                path = self.root / name
                path.touch()
                link = self.root / "outside"
                link.hardlink_to(path)
                try:
                    with patch.object(client.portable_archive, "_read_text",
                                      wraps=client.portable_archive._read_text) as read:
                        self.error("invalid_input", self.channel.preview, self.manifest, **OPTIONS)
                        self.assertNotIn(name, [call.args[1] for call in read.call_args_list])
                finally:
                    link.unlink()
        self.assertFalse(self.process.calls)

    def test_source_bom_must_not_be_normalized(self):
        self.manifest.write_bytes(b"\xef\xbb\xbf{}")
        self.error("invalid_input", self.channel.preview, self.manifest, **OPTIONS)
        self.assertFalse(self.process.calls)

    def test_stopped_requires_explicit_start(self):
        self.process.running = False
        self.error("distribution_stopped", self.channel.probe)
        self.assertFalse(self.process.requests)
        client.Channel(TARGET, self.root, COST, start=True).probe()
        self.assertEqual(self.process.requests[-1]["action"], "probe")

    def test_uid_mismatch_before_worker(self):
        self.process.uid = "0"
        self.error("wrong_user", self.channel.probe)
        self.assertFalse(self.process.requests)

    def test_missing_interpreter_or_entry(self):
        for path, code in ((TARGET.python, "python_missing"), (TARGET.entry, "entry_missing")):
            self.process.missing = path
            self.error(code, self.channel.probe)
            self.assertFalse(self.process.requests)

    def test_version_identity_or_id_mismatch_stops_before_transfer(self):
        for change, code in ((dict(version=2), "incompatible"), (dict(version=True), "incompatible"),
                             (dict(id="other"), "invalid_response"),
                             (dict(result={"target": {}}), "wrong_target")):
            self.process.fail = lambda a, r: subprocess.CompletedProcess([], 0, encode(dict(r, **change)), b"")
            self.error(code, self.channel.preview, self.manifest, **OPTIONS)
        self.assertEqual([m["action"] for m in self.process.requests], ["hello"] * 4)

    def test_no_success_from_exit_status(self):
        self.process.fail = lambda a, r: subprocess.CompletedProcess([], 0, b"{}", b"")
        self.error("invalid_response", self.channel.probe)

    def test_stdin_only_even_with_long_special_source_name(self):
        root = self.root
        for _ in range(12):
            root = root / "中文 & $(touch bad) %PATH%"
        root.mkdir(parents=True)
        manifest = root / "studio_export.json"
        manifest.write_bytes(FILES[manifest.name].encode())
        self.assertGreater(len(str(manifest)), 260)
        with patch.object(client, "_mount", return_value="unavailable"):
            result = self.channel.preview(manifest, **OPTIONS)
        self.assertEqual(result["mount"], "unavailable")
        self.assertTrue(all("touch bad" not in str(args) for args, _ in self.process.calls))

    def test_host_choices_cannot_change_while_launching(self):
        request = dict(OPTIONS["request"])
        def change(*args):
            request["cores"] = 2
            self.channel.storage["work"] += 50
            return {}
        with patch.object(client, "windows_volumes", side_effect=change):
            self.channel.preview(self.manifest, request=request, limits=OPTIONS["limits"])
        body = self.process.requests[-1]["body"]
        self.assertEqual(body["storage"], COST)
        self.assertEqual(body["request"], OPTIONS["request"])

    def tamper(self, kind, change):
        def fake(action, reply):
            if action == kind:
                change(reply["result"])
            return subprocess.CompletedProcess([], 0, encode(reply), b"")
        self.process.fail = fake

    def test_hello_requires_integer_uid(self):
        self.tamper("hello", lambda r: r["target"].update(uid=1000.0))
        self.error("wrong_target", self.channel.probe)

    def test_no_empty_or_undercharged_volume_receipts(self):
        for change in (lambda r: r.update(volumes={}),
                       lambda r: r["volumes"]["volumes"]["dev"].update(required_bytes=300),
                       lambda r: r["volumes"]["volumes"]["dev"].update(free_bytes=400)):
            self.tamper("probe", change)
            self.error("invalid_response", self.channel.probe)

    def test_preview_is_bound_to_actual_budget_and_hash(self):
        def swap(result):
            plan = result["plan"]
            del plan["plan_id"]
            plan["budget"]["v5"]["cores"] += 1
            plan["plan_id"] = fingerprint(plan)
        for change in (swap, lambda r: r["plan"].update(plan_id=PLAN),
                       lambda r: r["live"].update(available_bytes=1)):
            self.tamper("preview", change)
            self.error("invalid_response", self.channel.preview, self.manifest, **OPTIONS)

    def test_ambiguous_receipts_include_valid_hashes_for_other_projects(self):
        self.channel.create(self.manifest, project="p1", plan_id=PLAN, **OPTIONS)
        for wrong in (dict(root="/else/p1"), dict(site="other"), dict(files={}),
                      dict(plan_id="b"*64), dict(backend="pbs"), dict(schema_version=True)):
            def swap(result):
                receipt = result["receipt"]
                del receipt["freeze_id"]
                receipt.update(wrong)
                receipt["freeze_id"] = fingerprint(receipt)
            self.tamper("create", swap)
            self.error("creation_unknown", self.channel.create, self.manifest, project="p1",
                       plan_id=PLAN, **OPTIONS)
        self.tamper("create", lambda r: r["receipt"].update(freeze_id=PLAN))
        self.error("creation_unknown", self.channel.create, self.manifest, project="p1", plan_id=PLAN,
                   **OPTIONS)

    def test_timeout_after_create_is_unknown_no_retry(self):
        def fail(action, reply):
            if action == "create":
                raise subprocess.TimeoutExpired("wsl", 1)
            return subprocess.CompletedProcess([], 0, encode(reply), b"")
        self.process.fail = fail
        self.error("creation_unknown", self.channel.create, self.manifest, project="p1", plan_id=PLAN,
                   **OPTIONS)
        self.assertEqual([m["action"] for m in self.process.requests], ["hello", "create"])

    def test_untrusted_options_and_paths_do_not_launch(self):
        for change in (dict(distro="--help"), dict(user="-u"), dict(uid=0), dict(uid=True),
                       dict(site="../x"), dict(python="python"), dict(entry="/a/../wsl_entry.py"),
                       dict(entry="/tmp/evil.py"), dict(user="root"), dict(python="/a\nb")):
            with self.assertRaises(ChannelError, msg=change):
                client.Channel(replace(TARGET, **change), self.root, COST).probe()
        for change in (dict(project="../x"), dict(project="/tmp"), dict(accept_changes=1),
                       dict(accept_concurrency="false"), dict(plan_id="x")):
            args = dict(OPTIONS, project="p1", plan_id=PLAN)
            self.error("invalid_request", self.channel.create, self.manifest, **dict(args, **change))
        self.assertFalse(self.process.calls)


class WireTests(unittest.TestCase):
    def test_no_duplicate_nonfinite_or_trailing_values(self):
        for wire in (b'{"x":0,"x":1}', b'{"x":NaN}', b'{"x":1e999}', b'{}{}', b'\xff'):
            with self.assertRaises(ChannelError):
                decode(wire)

    def test_corruption_is_detected(self):
        data = packet(FILES)
        data["files"]["inputs/A.pdb"] += "\r"
        with self.assertRaises(ChannelError):
            unpack(data)

    def test_forbidden_members(self):
        for name in ("inputs/../bad.sdf", "/tmp/X", "inputs/CON.sdf", "inputs/x.sh",
                     "site.json", "inputs/a.pdb", "inputs/x.pdb\n"):
            with self.assertRaises(ChannelError, msg=name):
                packet({**FILES, name: "x"})

    def test_bom_is_not_silently_stripped(self):
        with self.assertRaises(ChannelError):
            packet({"studio_export.json": "\ufeff{}"})
