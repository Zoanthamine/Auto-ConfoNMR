"""T23. Isolated ledger events, private publication and project-wide ordering."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
import json
import os
import sys
import threading
import unittest
from unittest.mock import patch

from ledger_fixtures import LedgerCase, NOW
from local_ledger import Conflict, Ledger
import managed_jobs as jobs
import project_files


class ManagedViewsTests(LedgerCase):
    def setUp(self):
        super().setUp()
        import managed_views
        self.views = managed_views
        if sys.platform != "linux":
            # Only exercise the pure aggregation and publication contracts here.
            self.enterContext(patch.object(managed_views, "_exclusive", side_effect=lambda path: nullcontext()))
        self.a = self.admit(key="a", candidates=["A"])
        self.manager = self.db.supervise()
        self.workers = {}
        self.enterContext(patch("managed_unit.current", side_effect=lambda inst, aid: self.workers[aid]))

    def start(self, run):
        aid, = self.ids(run)
        worker = replace(self.worker(len(self.workers)+1), instance=self.db._store.instance, unit=aid)
        self.workers[aid] = worker
        self.manager.reserve(aid, **NOW)
        self.manager.register(aid, worker)
        permit = self.manager.grant(aid, worker, **NOW)
        self.manager._consume(aid, worker, permit, managed=True, **NOW)
        session = jobs.Session(self.manager, aid, worker)
        session._claim_entry()
        session.pulse()
        return session

    def values(self, candidate, stage="gfn2"):
        path = self.project / "过程文件" / candidate / "sampling" / stage
        return dict(argv=["fixture"], cwd=str(path), log=str(path / "job.log"), returncode=0)

    def test_offline_project_includes_unsubmitted_then_new_run(self):
        self.assertIsNone(self.views.read(self.db, self.a))
        snapshot = self.views.refresh(self.db, self.a)
        a, b = snapshot["candidates"]
        self.assertEqual([a["state"], b["state"]], ["queued", "unsubmitted"])
        self.assertIsNone(b["attempt_id"])
        run_b = self.admit(key="b", candidates=["B"])
        session = self.start(run_b)
        session.report(1, "started", self.values("B"))
        result = self.views.refresh(self.db, self.a)
        self.assertEqual(result, self.views.read(Ledger(), run_b))
        a, b = result["candidates"]
        self.assertEqual((a["candidate"], a["run_id"], a["number"]), ("A", self.a, 0))
        self.assertEqual((b["candidate"], b["run_id"], b["number"]), ("B", run_b, 1))
        self.assertEqual(b["attempt_id"], session.aid)
        self.assertEqual(b["connection"], "connected")
        self.assertTrue(b["heartbeat"].endswith("+00:00"))
        self.assertEqual(result["seq"], b["seq"])
        self.assertEqual(b["utc"], jobs.history(self.db, run_b)[-1]["utc"])
        self.assertEqual(b["stage"], "GFN2聚类")
        self.assertNotIn("permit", json.dumps(result))
        self.assertFalse(self.project.exists())

    def test_late_events_and_log_tail_never_rewind_progress(self):
        owner = self.start(self.a)
        first = self.values("A", "crest_gfn2")
        last = self.values("A")
        self.assertTrue(owner.report(1, "started", first))
        self.assertTrue(owner.report(3, "finished", last))
        path = self.project / "运行日志" / "software_events.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(event="started", **first)), encoding="utf-8")
        lock = self.project / ".workflow.guard_cand_A"
        lock.mkdir()
        with patch("subprocess.Popen", side_effect=AssertionError), \
                patch("project_views.collect", side_effect=AssertionError), \
                patch("progress_status.recent_events", side_effect=AssertionError):
            initial = self.views.refresh(self.db, self.a)
            self.assertFalse(owner.report(2, "started", first))
            later = self.views.refresh(self.db, self.a)
        self.assertEqual(initial["seq"], later["seq"])
        a = later["candidates"][0]
        self.assertEqual(a["software"], dict(number=3, event="finished", values=last))
        self.assertEqual((a["number"], a["started"], a["finished"]), (3, 1, 1))
        self.assertEqual(a["state"], "consumed")
        self.assertTrue(lock.is_dir())
        self.db.supervise()
        self.assertFalse(owner.report(4, "started", first))
        stale = self.views.refresh(self.db, self.a)["candidates"][0]
        self.assertEqual(stale["connection"], "unknown")
        self.assertEqual(stale["software"], a["software"])
        self.assertEqual(stale["finished"], a["finished"])
        self.assertGreater(stale["seq"], a["seq"])

    def test_distinct_projects_and_outside_event_path(self):
        session = self.start(self.a)
        self.assertTrue(session.report(1, "started", self.values("B")))
        a = self.views.refresh(self.db, self.a)
        self.assertIsNone(a["candidates"][0]["stage"])
        other = self.admit(project=self.other)
        self.assertIsNone(self.views.read(self.db, other))
        b = self.views.refresh(self.db, other)
        self.assertEqual(b["candidates"][0]["number"], 0)
        self.assertNotEqual(a["project"], b["project"])
        self.assertEqual(self.views.read(self.db, self.a), a)
        with self.assertRaises(Conflict):
            self.views.refresh(self.db, "unknown")

    def test_failed_replace_preserves_previous_snapshot(self):
        before = self.views.refresh(self.db, self.a)
        self.start(self.a)
        with patch("project_files.publish_directory", side_effect=OSError), self.assertRaises(OSError):
            self.views.refresh(self.db, self.a)
        self.assertEqual(self.views.read(self.db, self.a), before)

    @unittest.skipUnless(sys.platform == "linux", "Linux project flock")
    def test_delayed_writer_cannot_replace_newer_snapshot_across_runs(self):
        import fcntl
        run_b = self.admit(key="b", candidates=["B"])
        a, b = self.start(self.a), self.start(run_b)
        a.report(1, "started", self.values("A"))
        writing, waiting, proceed = threading.Event(), threading.Event(), threading.Event()
        atomic, flock = project_files.atomic_text, fcntl.flock

        def delay(path, text):
            if not writing.is_set():
                writing.set()
                self.assertTrue(proceed.wait(10))
            atomic(path, text)

        def observe(fd, op):
            if op == fcntl.LOCK_EX and writing.is_set():
                waiting.set()
            return flock(fd, op)

        with patch("project_files.atomic_text", side_effect=delay), \
                patch("fcntl.flock", side_effect=observe), ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.views.refresh, self.db, self.a)
            try:
                self.assertTrue(writing.wait(10))
                # No database transaction may span publication.
                b.report(1, "started", self.values("B"))
                a.report(2, "finished", self.values("A"))
                second = pool.submit(self.views.refresh, Ledger(), run_b)
                self.assertTrue(waiting.wait(10))
            finally:
                proceed.set()
            older, newer = first.result(), second.result()
        self.assertLess(older["seq"], newer["seq"])
        self.assertEqual(self.views.read(self.db, self.a), newer)
        self.assertEqual([r["number"] for r in newer["candidates"]], [2, 1])
        self.assertEqual([r["finished"] for r in newer["candidates"]], [1, 0])
        for p in self.state.glob("*.json"):
            self.assertEqual(os.stat(p).st_mode & 0o077, 0)

    def test_same_batch_and_queued_cancel_preserve_each_others_state(self):
        batch = self.admit(project=self.other)
        a, b = jobs.status(self.db, batch)
        jobs.cancel(self.db, **{key: a[key] for key in ("run_id", "candidate", "attempt_id", "version")})
        first, second = self.views.refresh(self.db, batch)["candidates"]
        self.assertEqual((first["connection"], first["outcome"]), ("closed", "cancelled"))
        self.assertEqual(first["attempt_id"], a["attempt_id"])
        self.assertEqual(second["attempt_id"], b["attempt_id"])
        self.assertEqual((second["state"], second["number"]), ("queued", 0))
        self.assertEqual(self.views.read(self.db, batch)["seq"], first["seq"])

    @unittest.skipUnless(sys.platform == "linux", "Linux private file links")
    def test_do_not_follow_links_or_write_under_the_project(self):
        original = self.views.refresh(self.db, self.a)
        path, = self.state.glob("view-*.json")
        lock = path.with_suffix(".lock")
        target = self.root / "unrelated"
        target.write_text(json.dumps(original), encoding="utf-8")
        target.chmod(0o600)
        lock.unlink()
        lock.symlink_to(target)
        with self.assertRaises(OSError):
            self.views.refresh(self.db, self.a)
        path.unlink()
        path.symlink_to(target)
        with self.assertRaises(ValueError):
            self.views.read(self.db, self.a)
        self.assertEqual(json.loads(target.read_bytes()), original)
        self.assertFalse(self.project.exists())
