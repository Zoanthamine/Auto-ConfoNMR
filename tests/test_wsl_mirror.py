"""T33. Only an entire, verified release may become visible on the destination."""
import errno
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

from project_staging import LOCAL_RECEIPT
import report_store as store
from site_probes import fingerprint
from test_wsl_jobs import Boundary
import wsl_mirror as mirror
from wsl_delivery import validate


class Interrupted(BaseException):
    pass


class MirrorTests(Boundary):
    def setUp(self):
        super().setUp()
        receipt = dict(backend="local", site=self.site["id"], root=str(self.project), schema_version=1)
        self.freeze = fingerprint(receipt)
        (self.project / LOCAL_RECEIPT).write_text(store.encoded(dict(receipt, freeze_id=self.freeze)))
        self.client = self.open(freeze=self.freeze)
        self.results = self.client.root / "results"
        self.source = self.project / "results"
        self.source.mkdir()
        self.old = self.publish("f", count=2)
        self.client.transfer(self.old)
        self.new = self.publish("a")
        self.stage = self.client.root / "staging" / self.new

    def publish(self, digit, count=96):
        version = "release_" + digit*32
        root = self.source / version
        (root / "S").mkdir(parents=True)
        (root / "S/诊断报告.html").write_bytes(b"<p>test</p>")
        for i in range(count - 1):
            (root / f"S/{i:02}.bin").write_bytes(bytes([i])*i + digit.encode())
        sample = dict(sample="S", folder="S", report="S/诊断报告.html",
                      inputs=f"results/{version}/_inputs_S", result=f"results/{version}/S")
        inputs = dict(authority="managed", config=dict(candidates=[dict(id="A")]),
                      candidates={"A": dict(attempt="a"*32, seal="b"*64, manifest="c"*64)},
                      samples=[dict(sample="S")], freeze_id=self.freeze)
        manifest = dict(schema=1, version=version, inputs=inputs, input_sha256=store.fingerprint(inputs),
                        samples=[sample], files=store.inventory(root), attachments={})
        raw = (store.encoded(manifest) + "\n").encode()
        (root / "manifest.json").write_bytes(raw)
        pointer = dict(version=version, input_sha256=manifest["input_sha256"],
                       manifest_sha256=hashlib.sha256(raw).hexdigest())
        (self.source / "latest.json").write_text(store.encoded(pointer))
        return version

    def latest(self):
        return store.latest(self.client.root)["version"]

    def interrupt(self, n):
        write = mirror._write
        count = 0

        def fail(path, data, **options):
            nonlocal count
            write(path, data, **options)
            if path.parent == self.stage / "S":
                count += 1
                if count == n:
                    raise Interrupted()

        with patch.object(mirror, "_write", side_effect=fail), self.assertRaises(Interrupted):
            self.client.transfer(self.new)
        self.assertEqual(self.latest(), self.old)
        self.assertFalse((self.results / self.new).exists())
        self.assertEqual(len(store.inventory(self.stage)), n)

    def resume(self, count):
        with patch("managed_reports.publish_local") as render, patch("managed_host.launch") as launch:
            result = self.open(freeze=self.freeze).transfer(self.new)
            render.assert_not_called()
            launch.assert_not_called()
        self.assertEqual(len(result["copied"]), 96-count)
        self.assertEqual(len(result["reused"]), count)
        self.assertEqual(store.latest(self.client.root), store.latest(self.project))
        self.assertEqual(store.inventory(self.results / self.new), store.inventory(self.source / self.new))
        self.assertEqual(len(store.inventory(self.results / self.old)), 3)
        return result

    def test_first_file_interrupted(self):
        self.interrupt(1)
        self.resume(1)

    def test_withdraw_during_read_discards_inflight_payload_then_resume_missing_only(self):
        self.interrupt(2)
        initial = store.inventory(self.stage)
        original = mirror._fetch
        revoked = False

        def guard():
            if revoked:
                raise PermissionError("withdrawn")

        def revoke(*args):
            nonlocal revoked
            result = original(*args)
            revoked = True
            return result

        with patch.object(mirror, "_fetch", side_effect=revoke), self.assertRaises(PermissionError):
            self.client.transfer(self.new, guard=guard)
        self.assertEqual(store.inventory(self.stage), initial)
        self.assertFalse(list(self.stage.parent.glob(".partial-*")))
        self.assertEqual(self.latest(), self.old)
        with (patch("pbs_scheduler.dispatch") as dispatch, patch("pbs_scheduler.send_one") as qsub,
              patch("workflow_execution._Candidate.run_orca") as orca,
              patch("nmrflow.run_candidate") as candidate):
            resumed = self.resume(2)
            for call in (dispatch, qsub, orca, candidate):
                call.assert_not_called()
        if dest := os.getenv("REPORT_TEST_EVIDENCE"):
            evidence = dict(before=self.old, quarantined=initial, new_files_after_revocation=0,
                            after=self.latest(), resumed=resumed, equal_inventory=True,
                            dispatch=dispatch.call_count, qsub=qsub.call_count, orca=orca.call_count,
                            attempts=candidate.call_count)
            (Path(dest) / "transfer.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")

    def test_withdraw_before_switch_keeps_prior_pointer_and_new_version_private(self):
        def guard():
            if (self.results / self.new).exists():
                raise PermissionError("withdrawn")

        with self.assertRaises(PermissionError):
            self.client.transfer(self.new, guard=guard)
        self.assertEqual(self.latest(), self.old)
        self.process.requests.clear()
        self.resume(96)
        self.assertNotIn("read", {r["action"] for r in self.process.requests})

    def test_mismatched_approved_inventory_fails_before_read_or_staging(self):
        manifest = self.client.manifest()
        manifest["files"]["S/00.bin"]["sha256"] = "d" * 64
        self.process.requests.clear()
        self.error("stale_release", self.client.transfer, self.new, expected=manifest)
        self.assertFalse(self.stage.exists())
        self.assertEqual(self.latest(), self.old)
        self.assertNotIn("read", {r["action"] for r in self.process.requests})

    def test_middle_interrupted_then_equal_size_corruption(self):
        self.interrupt(48)
        (self.stage / "S/00.bin").write_bytes(b"x")
        result = self.resume(47)
        self.assertIn("S/00.bin", result["copied"])
        self.assertNotIn("S/01.bin", result["copied"])

    def test_last_file_interrupted_and_committed_replay_need_no_payload(self):
        self.interrupt(96)
        self.process.requests.clear()
        self.resume(96)
        self.resume(96)
        self.assertNotIn("read", {r["action"] for r in self.process.requests})

    def test_full_volume_preserves_old_pointer(self):
        with patch.object(mirror, "_write", side_effect=OSError(errno.ENOSPC, "full")):
            self.error("windows_space", self.client.transfer, self.new)
        self.assertEqual(self.latest(), self.old)
        self.resume(0)

    def test_occupied_name_not_merged(self):
        path = self.results / self.new
        path.mkdir()
        (path / "extra").touch()
        self.error("mirror_conflict", self.client.transfer, self.new)
        self.assertEqual(list(path.iterdir()), [path / "extra"])
        self.assertEqual(self.latest(), self.old)

    def test_late_version_rejected_even_during_copy(self):
        write = mirror._write

        def switch(path, data, **options):
            write(path, data, **options)
            if path.name == "00.bin":
                self.next = self.publish("0", count=2)

        with patch.object(mirror, "_write", side_effect=switch):
            self.error("stale_release", self.client.transfer, self.new)
        self.assertEqual(self.latest(), self.old)
        self.client.transfer(self.next)
        self.error("stale_release", self.client.transfer, self.new)
        self.assertEqual(self.latest(), self.next)

    def test_reject_damaged_server_and_unrelated_freeze(self):
        self.error("invalid_report", self.open().manifest)
        (self.source / self.new / "S/00.bin").write_bytes(b"x")
        self.error("invalid_report", self.client.transfer, self.new)
        self.assertEqual(self.latest(), self.old)

    def test_linked_staged_file_not_read_or_replaced(self):
        self.interrupt(1)
        path = self.stage / "S/00.bin"
        other = self.root / "outside"
        other.hardlink_to(path)
        self.error("mirror_conflict", self.client.transfer, self.new)
        self.assertEqual(other.read_bytes(), b"a")
        self.assertEqual(self.latest(), self.old)

    def test_bad_paths_sizes_and_windows_aliases_rejected_before_writes(self):
        base = self.client.manifest()
        for name in ("../x", "S/../bad", "S/00.bin:ads", "S/NUL.txt", "s/x", "manifest.JSON",
                     "S/01.BIN", "S/a.", "S/00.bin/sub", "/a", "C:/abs", "S/a\\x"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate(dict(base, files=dict(base["files"], **{name:base["files"]["S/00.bin"]})),
                         self.freeze)
        for size in (True, -1, 2**63, 1.5):
            with self.assertRaises(ValueError):
                bad = dict(base["files"])
                bad["S/00.bin"] = dict(bad["S/00.bin"], size=size)
                validate(dict(base, files=bad), self.freeze)
        self.assertFalse(self.stage.exists())

    def test_malformed_or_cross_version_reply_never_commits(self):
        def damage(action, reply):
            if action == "read":
                reply["result"]["digest"] = "0"*64
        self.change = damage
        self.error("invalid_response", self.client.transfer, self.new)
        self.assertEqual(self.latest(), self.old)

    def test_no_client_paths(self):
        self.error("invalid_request", self.client.transfer, "../../escape")
        self.error("invalid_request", self.client._call, "read", path="job.json")
        self.error("invalid_request", self.client._call, "manifest", version=self.new)
        self.assertEqual(self.latest(), self.old)

    def test_staging_directory_full(self):
        mkdir = Path.mkdir

        def full(path, *args, **kwargs):
            if path == self.stage:
                raise OSError(errno.ENOSPC, "full")
            return mkdir(path, *args, **kwargs)

        with patch.object(Path, "mkdir", full):
            self.error("windows_space", self.client.transfer, self.new)
        self.assertEqual(self.latest(), self.old)

    def test_second_metadata_link_added_while_opening(self):
        pointer = self.source / "latest.json"
        alias = self.root / "second-pointer"
        original = Path.open

        def link(path, *args, **kwargs):
            if path == pointer and not alias.exists():
                alias.hardlink_to(path)
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", link):
            self.error("invalid_report", self.client.manifest)
        self.assertTrue(alias.exists())

    def test_source_metadata_must_be_unlinked_before_open(self):
        for path in (self.project / LOCAL_RECEIPT, self.source / "latest.json",
                     self.source / self.new / "manifest.json"):
            with self.subTest(path=path):
                alias = self.root / ("alias-" + path.name)
                alias.hardlink_to(path)
                opened = []
                original = Path.open

                def track(p, *args, **kwargs):
                    opened.append(p)
                    return original(p, *args, **kwargs)

                with patch.object(Path, "open", track):
                    self.error("invalid_report", self.client.transfer, self.new)
                self.assertNotIn(path, opened)
                alias.unlink()
        self.assertEqual(self.latest(), self.old)

    def test_changed_parent_during_fetch_never_receives_bytes(self):
        outside = self.root / "elsewhere"
        outside.mkdir()
        marker = outside / "00.bin"
        marker.write_bytes(b"untouched")
        fetch = mirror._fetch

        def change(*args):
            data = fetch(*args)
            folder = self.stage / "S"
            folder.rename(self.root / "saved")
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(outside), str(folder))
            else:
                folder.symlink_to(outside, target_is_directory=True)
            return data

        with patch.object(mirror, "_fetch", side_effect=change):
            self.error("mirror_conflict", self.client.transfer, self.new)
        self.assertEqual(marker.read_bytes(), b"untouched")
        self.assertEqual(list(outside.iterdir()), [marker])
        self.assertEqual(self.latest(), self.old)

    def test_pointer_failure_reuses_renamed_directory(self):
        with patch.object(mirror, "atomic_text", side_effect=OSError(errno.ENOSPC, "full")):
            self.error("windows_space", self.client.transfer, self.new)
        self.assertEqual(self.latest(), self.old)
        self.process.requests.clear()
        self.resume(96)
        self.assertNotIn("read", {r["action"] for r in self.process.requests})
