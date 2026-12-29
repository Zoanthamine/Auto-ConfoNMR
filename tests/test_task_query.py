"""A02. Run the same offline contract with both trusted compositions."""
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from task_query_cases import CAP, NOW, REQUEST, BATCH, ATTEMPT, fixture, multi_batch, sample
from task_query_observer import observe
from task_host import bind_memory


class Contract(unittest.TestCase):
    def setUp(self):
        self.cases = self.enterContext(fixture())

    def test_future_event_cannot_hide_behind_an_older_attempt(self):
        import json
        ledger = self.cases.record.ledger
        with ledger._store.transaction("test") as db:
            value = json.loads(db.execute("SELECT snapshot FROM projects").fetchone()[0])
            value["candidates"] = ["A", "B"]
            db.execute("UPDATE projects SET snapshot=?", (json.dumps(value),))
            db.execute("UPDATE runs SET members=?", ('["A","B"]',))
            db.execute("""INSERT INTO attempts(attempt_id,run_id,project,candidate,state)
                          SELECT ?,run_id,project,'B',state FROM attempts""", ("b"*32,))
            future = (NOW+timedelta(seconds=1)).isoformat()
            db.execute("INSERT INTO events VALUES(2,?,?,'B',?,'queued',0)", (future, BATCH, "b"*32))
        self.cases.record = replace(self.cases.record, candidates=("A","B"))
        with observe(self.cases):
            self.assertEqual(self.cases.host("native").query(REQUEST).status, "unknown")
        with ledger._store.transaction("test") as db:
            db.execute("UPDATE events SET utc=? WHERE seq=2", (NOW.isoformat(),))
        with observe(self.cases):
            self.assertEqual(self.cases.host("native").query(REQUEST).status, "available")

    def test_granted_or_consumed_permit_does_not_confirm_launch(self):
        for state in ("permitted", "consumed"):
            self.cases.memory.reply["batches"][0]["attempts"][0]["state"] = state
            host = self.cases.host("memory")
            page = host.page(host.query(REQUEST))
            self.assertNotIn("运行中", page)
            self.assertNotIn("启动中", page)
            self.assertIn("待核实", page)

    def check(self, expected, cap=CAP, req=REQUEST, *, access=True):
        results = []
        for source in ("memory", "native"):
            with self.subTest(source=source), observe(self.cases) as counts:
                host = self.cases.host(source, cap)
                view = host.query(req)
                page = host.page(view)
                self.assertEqual(view.status, expected)
                self.assertEqual(view.source, source)
                self.assertEqual(counts["readonly_connections"], int(source == "native" and access))
                self.assertNotIn("<button", page)
                self.assertNotIn("href=", page)
                self.assertNotIn("script", page)
                self.assertNotIn(str(self.cases.root), page)
                if expected in {"denied", "missing", "unknown"}:
                    self.assertFalse(view.batches)
                    self.assertIn("未核实", page)
                results.append(replace(view, source="memory"))
        self.assertEqual(*results)

    def test_same_query_from_both_hosts(self):
        self.check("available")
        view = self.cases.host("native").query(REQUEST)
        self.assertEqual(view.batches[0].batch, BATCH)
        self.assertEqual(view.batches[0].attempts[0].attempt, ATTEMPT)
        self.assertEqual(view.confirmed_at, sample()["confirmed_at"])

    def test_unknown_target_or_principal_never_opens_reader(self):
        for request in (replace(REQUEST, site="other"), replace(REQUEST, subject="other"),
                        replace(REQUEST, request="7" * 64), replace(REQUEST, request="../run")):
            self.check("denied", req=request, access=False)

    def test_fail_closed_before_connecting(self):
        self.check("denied", None, access=False)
        for overrides in (dict(version=2), dict(version=True), dict(allowed=False),
                          dict(allowed="yes"), dict(expires=NOW), dict(channel="wsl"),
                          dict(channel="ssh"), dict(scheduler="pbs"), dict(site="unknown"),
                          dict(subject="unknown")):
            self.check("denied", replace(CAP, **overrides), access=False)

    def test_absent_request_is_not_permission_to_resubmit(self):
        self.cases.memory.reply = None
        with self.cases.record.ledger._store.transaction("test") as db:
            db.execute("UPDATE runs SET request_key='other'")
        self.check("missing")

    def test_disconnect_and_protocol_drift_hide_private_data(self):
        with (patch.object(self.cases.memory, "read", side_effect=ConnectionError("private")),
              patch("native_task_reader.NativeReader.read", side_effect=ConnectionError("private"))):
            self.check("unknown", access=False)
        for mutation in (dict(version=42), dict(extra="private"), dict(batches=[]),
                         dict(site="elsewhere"), dict(subject="peer"), dict(request="0"*64),
                         dict(confirmed_at="tomorrow"), dict(confirmed_at=(NOW+timedelta(seconds=1)).isoformat())):
            bad = {**sample(), **mutation}
            self.cases.memory.reply = bad
            with patch("native_task_reader.NativeReader.read", return_value=bad):
                self.check("unknown", access=False)

    def test_malformed_batches_and_attempts_are_never_partially_trusted(self):
        good = sample()["batches"][0]
        attempt = good["attempts"][0]
        for batch in ({**good, "extra": "private"}, {**good, "batch": "a/b"},
                      {**good, "status": "succeeded"}, {**good, "attempts": []},
                      {**good, "attempts": [attempt, attempt]},
                      {**good, "attempts": [{**attempt, "state": "completed"}]},
                      {**good, "attempts": [{**attempt, "pid": 20}]},
                      {**good, "attempts": [{**attempt, "uncertain": 0}]}):
            bad = {**sample(), "batches": [batch]}
            self.cases.memory.reply = bad
            with patch("native_task_reader.NativeReader.read", return_value=bad):
                self.check("unknown", access=False)

    def test_stale_receipt_is_only_historical(self):
        old = (NOW - timedelta(days=2)).isoformat()
        self.cases.memory.reply["confirmed_at"] = old
        with self.cases.record.ledger._store.transaction("test") as db:
            db.execute("UPDATE events SET utc=?", (old,))
        self.check("stale")

    def test_project_freeze_owner_and_instance_must_match(self):
        for field, value in (("freeze_id", "0"*64), ("owner", "stranger"), ("instance", "a"*32),
                             ("candidates", ("A", "B"))):
            record = replace(self.cases.record, **{field: value})
            with patch.object(self.cases, "record", record), observe(self.cases):
                view = self.cases.host("native").query(REQUEST)
                self.assertEqual(view.status, "denied")
                self.assertFalse(view.batches)

    def test_multi_batch_and_uncertainty(self):
        cap, request, reader = multi_batch()
        host = bind_memory(cap, reader, clock=lambda: NOW)
        with observe(self.cases):
            self.assertEqual(self.cases.host("native", cap).query(request).status, "denied")
            view = host.query(request)
            self.assertEqual(view.status, "unknown")
            page = host.page(view)
            for label in ["已受理", "待核实", "未发送", "group-3"]:
                self.assertIn(label, page)
            reader.reply["batches"][1]["status"] = "rejected"
            self.assertIn("已拒绝", host.page(host.query(request)))
            reader.reply["batches"].pop()
            self.assertEqual(host.query(request).status, "rejected")

    def test_unconfirmed_attempt_stays_unknown_on_both_paths(self):
        self.cases.memory.reply["batches"][0]["attempts"][0].update(state="consumed", uncertain=True)
        with self.cases.record.ledger._store.transaction("test") as db:
            db.execute("UPDATE attempts SET state='consumed', uncertain=1")
            db.execute("UPDATE events SET state='consumed', uncertain=1")
        for source in ("memory", "native"):
            with observe(self.cases):
                host = self.cases.host(source)
                view = host.query(REQUEST)
                self.assertEqual(view.status, "unknown")
                self.assertIn("待核实", host.page(view))

    def test_mismatched_registered_root_is_not_an_accepted_record(self):
        with self.cases.record.ledger._store.transaction("test") as db:
            db.execute("UPDATE projects SET root='other'")
        with observe(self.cases):
            self.assertEqual(self.cases.host("native").query(REQUEST).status, "denied")

    def test_missing_control_event_never_yields_a_confirmed_attempt(self):
        with self.cases.record.ledger._store.transaction("test") as db:
            db.execute("DELETE FROM events")
        with observe(self.cases):
            view = self.cases.host("native").query(REQUEST)
            self.assertEqual(view.status, "unknown")
            self.assertFalse(view.batches)

    def test_ambiguous_project_fields_are_unconfirmed(self):
        import json
        store = self.cases.record.ledger._store
        with store.transaction() as db:
            original = db.execute("SELECT snapshot FROM projects").fetchone()[0]
        for malformed in (json.dumps(dict(json.loads(original), candidates="A")),
                          '{"freeze_id":"different",' + original[1:]):
            with store.transaction("test") as db:
                db.execute("UPDATE projects SET snapshot=?", (malformed,))
            with observe(self.cases):
                view = self.cases.host("native").query(REQUEST)
                self.assertEqual(view.status, "unknown")
                self.assertFalse(view.batches)

    def test_wal_header_stops_before_sqlite_can_create_any_sidecars(self):
        store = self.cases.record.ledger._store
        with store.path.open("r+b") as stream:
            stream.seek(18)
            stream.write(b"\x02\x02")
        with patch("sqlite3.connect", side_effect=AssertionError("WAL may create shared memory")):
            view = self.cases.host("native").query(REQUEST)
        self.assertEqual(view.status, "unknown")

    def test_read_only_transaction_rejects_write_and_unsafe_files(self):
        store = self.cases.record.ledger._store
        with store.transaction(read_only=True) as db:
            self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM runs")
        with self.assertRaises(ValueError), store.transaction("change", read_only=True):
            self.fail()
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(store.path) + suffix)
            sidecar.touch()
            try:
                before = self.cases.root.stat().st_mtime_ns
                self.assertEqual(self.cases.host("native").query(REQUEST).status, "unknown")
                self.assertTrue(sidecar.exists())
                self.assertEqual(before, self.cases.root.stat().st_mtime_ns)
            finally:
                sidecar.unlink()

    def test_observer_catches_even_transient_mistakes(self):
        with self.assertRaisesRegex(AssertionError, "writes"), observe(self.cases):
            (self.cases.root / "mistake").write_bytes(b"")
        self.assertFalse((self.cases.root / "mistake").exists())
        self.cases.memory.reply["subject"] = "wrong"
        with self.assertRaises(AssertionError):
            self.assertEqual(self.cases.host("memory").query(REQUEST).status, "available")
