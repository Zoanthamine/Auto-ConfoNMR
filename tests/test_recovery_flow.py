"""T24. Real frozen V5 control flow with fake tools, process identity and exit."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
import subprocess
import sys
from unittest.mock import patch

import ledger_store
import managed_host_case
import managed_jobs as jobs
import managed_v5
import nmrflow
from local_ledger import Conflict, Ledger
from test_freeze_local import LocalCase, snapshot
from test_plan_budget import LIMITS


class FlowCase(LocalCase):
    members = ("A", "B")

    def setUp(self):
        original = nmrflow.run_candidate
        super().setUp()
        self.enterContext(patch.object(nmrflow, "run_candidate", original))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.dict(sys.modules, openconf=None))
        self.enterContext(patch("ledger_store._directory", return_value=self.root / "private"))
        self.ledger = Ledger.initialize(LIMITS)
        _, receipt = self.create(edits=dict(task_preset="conformers_only",
                                           modules=dict(conformer_weight="gfn2_energy")))
        self.freeze = receipt["freeze_id"]
        self.output = self.project / "过程文件"
        self.run_id = self.ledger.admit(self.project, key="first", site=self.site, freeze_id=self.freeze,
                                        candidates=self.members)
        self.calls = []

    def execute(self, cid, *, fail=False):
        from ledger_dispatch import Worker
        aid = self.row(cid)["attempt_id"]
        worker = Worker(owner=self.ledger.owner, instance=self.ledger._store.instance, boot_id="boot",
                        pid=123, start_ticks=100, pgid=123, unit=aid)
        with self.ledger._store.transaction("fixture") as db:
            db.execute("UPDATE attempts SET state='consumed' WHERE attempt_id=?", (aid,))
            db.execute("INSERT INTO units(attempt_id,entry) VALUES (?,1)", (aid,))
        argv = ["managed_v5.py", *managed_v5._argv(self.project, cid)]

        def tool(*args, **kwargs):
            self.calls.append(cid)
            if fail:
                return subprocess.CompletedProcess([], 7)
            return managed_host_case.fixed_tool(*args, **kwargs)

        with (patch("managed_v5._parent", return_value=True), patch("subprocess.run", side_effect=tool),
              patch("managed_unit.current", return_value=worker), patch.object(sys, "argv", argv),
              patch.object(sys, "stdin", io.StringIO(aid))):
            if fail:
                with self.assertRaisesRegex(ValueError, "Command failed"):
                    managed_v5._main()
            else:
                managed_v5._main()
        code = int(fail)
        with self.ledger._store.transaction("fixture") as db:
            jobs._exit(db, aid, "failed" if fail else "verifying",
                       dict(started=True, v5_authorized=True, returncode=code, signals=[],
                            reaped=[dict(pid=123, returncode=code)], empty=True))

    def row(self, cid):
        return next(r for r in jobs.status(self.ledger, self.run_id) if r["candidate"] == cid)

    def request(self, cid):
        row = self.row(cid)
        return dict(key="retry-" + cid, freeze_id=self.freeze, site=self.site,
                    **{k: row[k] for k in ("run_id", "candidate", "attempt_id", "version")})

    def assess(self):
        import managed_recovery
        return managed_recovery.assess(Ledger(), self.run_id, site=self.site)

    def retry(self, **request):
        import managed_recovery
        return managed_recovery.retry(Ledger(), **request)


class RecoveryTests(FlowCase):
    def setUp(self):
        super().setUp()
        self.execute("A")
        self.execute("B", fail=True)
        self.request_b = self.request("B")

    def test_partial_failure_explicit_retry_then_success(self):
        before = snapshot(self.output / "A")
        failed = snapshot(self.output / "B")
        counts = self.calls.copy()
        review = self.assess()
        self.assertEqual(review["state"], "partial_failure")
        self.assertEqual(review["verified"], ["A"])
        self.assertEqual(review["retryable"], ["B"])
        with self.assertRaises(Conflict):
            self.retry(**self.request("A"))
        new = self.retry(**self.request_b)
        self.assertEqual(self.row("B")["attempt_id"], new)
        self.assertNotEqual(new, self.request_b["attempt_id"])
        self.assertEqual(self.calls, counts)
        self.assertEqual(self.row("B")["state"], "queued")
        self.assertFalse((self.output / "B").exists())
        self.assertEqual(self.retry(**dict(self.request_b, site={})), new)
        self.execute("B")
        self.assertEqual(self.assess()["state"], "succeeded")
        self.assertEqual(self.assess()["verified"], ["A", "B"])
        self.assertEqual(self.calls.count("A"), counts.count("A"))
        self.assertEqual(before, snapshot(self.output / "A"))
        events = jobs.history(self.ledger, self.run_id)
        self.assertEqual([r["candidate"] for r in events if r["kind"] == "v5"], ["A", "B", "B"])
        retry, = [r["data"] for r in events if r["kind"] == "retry"]
        archive = self.output / retry["archive"]["directory"]
        self.assertEqual(snapshot(archive / "B"), failed)
        self.assertEqual(self.retry(**self.request_b), new)

    def test_distinct_keys_cannot_repeat_an_attempt(self):
        old = self.request_b
        for change in (dict(version=0), dict(key="first"), dict(freeze_id="a"*64),
                       dict(attempt_id=self.row("A")["attempt_id"])):
            with self.subTest(change=change), self.assertRaises(Conflict):
                self.retry(**dict(old, **change))
        new = self.retry(**old)
        with self.assertRaises(Conflict):
            self.retry(**dict(old, key="another"))
        self.assertEqual(self.row("B")["attempt_id"], new)

    def test_concurrent_replay_moves_one_directory(self):
        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(lambda _: self.retry(**self.request_b), range(4)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(sum(e["kind"] == "retry" for e in jobs.history(self.ledger, self.run_id)), 1)

    def test_mutations_cannot_become_success_or_allow_reuse(self):
        for path in (self.project / "inputs/A.sdf", self.project / "workflow/resources/isostat",
                     self.project / "job.json", self.output / "A/conformers.json",
                     self.output / "A/state.json", self.output / "A/sampling/receipt.json",
                     self.output / "B/state.json"):
            with self.subTest(file=path.name):
                raw = path.read_bytes()
                path.write_bytes(raw + b" ")
                with self.assertRaises(ValueError):
                    self.retry(**self.request_b)
                self.assertEqual(self.row("B")["attempt_id"], self.request_b["attempt_id"])
                self.assertTrue((self.output / "B").is_dir())
                path.write_bytes(raw)

    def test_zero_exit_requires_attempt_evidence_even_if_public_files_are_intact(self):
        before = snapshot(self.output / "A")
        with self.ledger._store.transaction("fixture") as db:
            db.execute("""DELETE FROM details WHERE kind='artifacts' AND seq IN
                          (SELECT seq FROM events WHERE candidate='A')""")
        review = self.assess()
        self.assertEqual(review["state"], "blocked")
        self.assertEqual(review["verified"], [])
        self.assertEqual(review["retryable"], [])
        with self.assertRaises(Conflict):
            self.retry(**self.request_b)
        self.assertEqual(snapshot(self.output / "A"), before)

    def test_heartbeat_during_site_probe_does_not_change_attempt_identity(self):
        self.retry(**self.request_b)
        b = self.row("B")
        with self.ledger._store.transaction("fixture") as db:
            db.execute("UPDATE attempts SET state='consumed' WHERE attempt_id=?", (b["attempt_id"],))
            db.execute("INSERT INTO units(attempt_id) VALUES(?)", (b["attempt_id"],))

        def pulse(*args, **kwargs):
            with self.ledger._store.transaction("fixture") as db:
                db.execute("UPDATE units SET heartbeat='2026-01-01T00:00:00+00:00' WHERE attempt_id=?",
                           (b["attempt_id"],))
            return self.diagnose(*args, **kwargs)

        self.probe.side_effect = pulse
        self.assertEqual(self.assess()["state"], "incomplete")

    def test_stale_guard_or_replaced_lock_never_reclaimed(self):
        guard = self.output / ".workflow.guard_cand_B"
        guard.mkdir()
        with self.assertRaises(ValueError):
            self.retry(**self.request_b)
        guard.rmdir()
        lock = self.output / (guard.name + ".lock")
        lock.write_bytes(b"unrelated")
        with self.assertRaises(ValueError):
            self.retry(**self.request_b)
        self.assertEqual(lock.read_bytes(), b"unrelated")

    def test_unknown_missing_or_mismatched_exit_does_not_allow_retry(self):
        old = self.row("B")["receipt"]
        for receipt in (None, dict(old, empty=False), dict(old, v5_authorized=False),
                        dict(old, reaped=[]), dict(old, returncode=0)):
            with self.ledger._store.transaction("fixture") as db:
                db.execute("UPDATE units SET receipt=? WHERE attempt_id=?",
                           (ledger_store.encode(receipt), self.request_b["attempt_id"]))
            with self.subTest(receipt=receipt), self.assertRaises(Conflict):
                self.retry(**self.request_b)
        self.assertTrue((self.output / "B").is_dir())

    def test_mismatched_child_and_malformed_evidence_block_only_affected_member(self):
        aid = self.request_b["attempt_id"]
        with self.ledger._store.transaction("fixture") as db:
            child = db.execute("SELECT child FROM units WHERE attempt_id=?", (aid,)).fetchone()[0]
            db.execute("UPDATE units SET child=? WHERE attempt_id=?",
                       (ledger_store.encode(dict(json.loads(child), start_ticks=777)), aid))
        self.assertEqual(self.assess()["state"], "blocked")
        with self.ledger._store.transaction("fixture") as db:
            db.execute("UPDATE units SET child=? WHERE attempt_id=?", (child, aid))
            db.execute("""UPDATE details SET data='{}' WHERE kind='artifacts' AND
                          seq IN (SELECT seq FROM events WHERE attempt_id=?)""", (aid,))
        self.assertEqual(self.assess()["verified"], ["A"])
        with self.assertRaises(Conflict):
            self.retry(**self.request_b)

    def during_archive(self, relative):
        path = self.output / relative
        saved = os.fsync
        injected = []

        def change(fd):
            saved(fd)
            if not injected and list(self.output.glob(".failed-*/inventory.json")):
                injected.append(True)
                path.write_bytes(path.read_bytes() + b" ")

        with patch("os.fsync", side_effect=change), self.assertRaises(Conflict):
            self.retry(**self.request_b)
        self.assertTrue(injected)
        self.assertEqual(self.row("B")["attempt_id"], self.request_b["attempt_id"])

    def test_changed_failure_during_archive_never_queued(self):
        self.during_archive("B/state.json")

    def test_changed_peer_during_archive_never_queued(self):
        self.during_archive("A/sampling/receipt.json")

    def test_uncommitted_retry_preserves_failure(self):
        from ledger_fixtures import interrupt, PowerLoss
        failed = snapshot(self.output / "B")
        with interrupt("retry.before_commit"), self.assertRaises(PowerLoss):
            self.retry(**self.request_b)
        self.assertEqual(self.row("B")["attempt_id"], self.request_b["attempt_id"])
        self.assertIsNone(self.ledger.lookup(self.project, self.request_b["key"]))
        self.assertTrue(any(snapshot(p) == failed for p in self.output.rglob("B") if p.is_dir()))
        self.assertEqual(self.ledger.reservations(), [])

    def test_lost_commit_response_recovers_without_files_or_a_second_move(self):
        from ledger_fixtures import interrupt, PowerLoss
        with interrupt("retry.after_commit"), self.assertRaises(PowerLoss):
            self.retry(**self.request_b)
        self.project.rename(self.root / "offline")
        self.assertEqual(self.retry(**self.request_b), self.row("B")["attempt_id"])


class AdmissionRace(FlowCase):
    members = ("B",)

    def test_first_admission_cannot_steal_retry_key_during_isolation(self):
        import attempt_artifacts
        self.execute("B", fail=True)
        request = self.request("B")
        isolate = attempt_artifacts.isolate
        admissions = []

        def interleave(*args, **kwargs):
            first = pool.submit(Ledger().admit, self.project, key=request["key"], site=self.site,
                                freeze_id=self.freeze, candidates=["A"])
            admissions.append(first)
            try:
                first.result(timeout=.5)
            except (Conflict, TimeoutError):
                pass
            return isolate(*args, **kwargs)

        with ThreadPoolExecutor(1) as pool, patch.object(attempt_artifacts, "isolate", interleave):
            new = self.retry(**request)
        with self.assertRaises(Conflict):
            admissions[0].result()
        self.assertEqual(self.row("B")["attempt_id"], new)


class OtherOutcomes(FlowCase):
    def test_queued_peer_cancel_during_quarantine_does_not_strand_failure(self):
        import attempt_artifacts
        self.execute("B", fail=True)
        peer = self.request("A")
        isolate = attempt_artifacts.isolate

        def cancel_then_move(*args, **kwargs):
            jobs.cancel(self.ledger, **{k: peer[k] for k in ("run_id", "candidate", "attempt_id", "version")})
            return isolate(*args, **kwargs)

        with patch.object(attempt_artifacts, "isolate", cancel_then_move):
            new = self.retry(**self.request("B"))
        self.assertEqual(self.row("B")["attempt_id"], new)
        self.assertEqual(self.assess()["candidates"]["A"]["state"], "cancelled")

    def test_two_failures_no_verified_result(self):
        self.execute("A", fail=True)
        self.execute("B", fail=True)
        review = self.assess()
        self.assertEqual(review["state"], "failed")
        self.assertEqual(review["verified"], [])
        self.assertEqual(review["retryable"], ["A", "B"])

    def test_old_log_and_queued_or_cancelled_cannot_imply_exit(self):
        run = self.output / "A"
        run.mkdir(parents=True)
        (run / "old.log").write_text("Candidate A complete")
        b = self.request("B")
        jobs.cancel(self.ledger, **{k: b[k] for k in ("run_id", "candidate", "attempt_id", "version")})
        self.assertEqual(self.assess()["verified"], [])
        self.assertEqual(self.assess()["retryable"], [])
        for cid in ("A", "B"):
            with self.assertRaises(Conflict):
                self.retry(**self.request(cid))
        self.assertTrue((run / "old.log").is_file())
