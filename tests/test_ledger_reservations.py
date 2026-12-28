"""T19. Serialize admission to the resource pool across all frozen roots."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading
from unittest.mock import patch

from ledger_fixtures import GIB, LIMITS, NOW, LedgerCase, PowerLoss, interrupt


class ReservationTests(LedgerCase):
    def setUp(self):
        super().setUp()
        self.manager = self.db.supervise()

    def test_two_projects_different_scratch_compete_for_two_groups(self):
        from ledger_capacity import CapacityError
        attempts = self.ids(self.admit()) + self.ids(self.admit(project=self.other))
        gate = threading.Barrier(4, timeout=20)

        def reserve(aid):
            gate.wait()
            try:
                self.manager.reserve(aid, **NOW)
                return True
            except CapacityError:
                return False

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(reserve, attempts)).count(True), 2)
        active = self.db.reservations()
        self.assertEqual(len(active), 2)
        self.assertEqual(sum(a["budget"]["memory_bytes"] for a in active), 24 * GIB)
        self.assertEqual(sum(a["budget"]["v5"]["cores"] for a in active), 8)
        self.assertEqual(len(self.db.events()), 6)

    def test_two_runs_do_not_bypass_one_project_width(self):
        from ledger_capacity import CapacityError
        site = dict(width=1)
        a, b = [self.ids(self.admit(name, [name], site=site))[0] for name in ("A", "B")]
        self.manager.reserve(a, site=site, observation=NOW["observation"])
        with self.assertRaises(CapacityError):
            self.manager.reserve(b, site=site, observation=NOW["observation"])
        self.manager.reserve(self.ids(self.admit(project=self.other))[0], **NOW)

    def test_disk_volume_totals_checked_across_two_scratch_directories(self):
        from ledger_capacity import CapacityError
        a, b = [self.ids(self.admit(project=p))[0] for p in (self.project, self.other)]
        obs = dict(limits=LIMITS, free={"device": 100})
        self.manager.reserve(a, site={}, observation=obs, costs={"scratch": ("device", 40),
                                                             "outputs": ("device", 20)})
        with self.assertRaises(CapacityError):
            self.manager.reserve(b, site={}, observation=obs, costs={"vhdx": ("device", 41)})
        self.assertEqual(len(self.db.reservations()), 1)
        self.manager.reserve(b, site={}, observation=obs, costs={"vhdx": ("device", 40)})

    def test_interruption_or_full_storage_does_not_leave_half_reserved(self):
        run = self.admit()
        a, _ = self.ids(run)
        with interrupt("reserve.row"), self.assertRaises(PowerLoss):
            self.manager.reserve(a, **NOW)
        connect = sqlite3.connect

        def full(*args, **kwargs):
            db = connect(*args, **kwargs)
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={pages}")
            db.execute("CREATE TEMP TRIGGER fill AFTER UPDATE OF state ON main.attempts "
                       "BEGIN UPDATE attempts SET worker=zeroblob(1048576) WHERE attempt_id=NEW.attempt_id; END")
            return db

        with patch("sqlite3.connect", side_effect=full), self.assertRaises(sqlite3.OperationalError) as error:
            self.manager.reserve(a, **NOW)
        self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_FULL)
        self.assertEqual(self.db.reservations(), [])
        self.assertEqual([x["state"] for x in self.db.attempts(run)], ["queued", "queued"])
        self.assertEqual(len(self.db.events()), 2)
        self.manager.reserve(a, **NOW)

    def test_changed_project_stops_before_reservation(self):
        a = self.ids(self.admit())[0]
        self.verify.side_effect = ValueError("project changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.manager.reserve(a, **NOW)
        self.assertEqual(self.db.reservations(), [])

    def test_active_attempt_cannot_disappear_with_its_project_metadata(self):
        first = self.ids(self.admit())
        other = self.ids(self.admit(project=self.other))[0]
        for aid in first:
            self.manager.reserve(aid, **NOW)
        db = sqlite3.connect(self.state / "ledger.sqlite3")
        try:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("DELETE FROM projects WHERE project=(SELECT project FROM attempts WHERE attempt_id=?)",
                       (first[0],))
            db.commit()
        finally:
            db.close()
        with self.assertRaises(ValueError):
            self.manager.reserve(other, **NOW)
        with self.assertRaises(ValueError):
            self.db.reservations()
