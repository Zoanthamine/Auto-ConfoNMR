"""T18. The atomic unit is the ordered request, never a partially inserted set."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import threading
from unittest.mock import patch

from ledger_fixtures import FREEZE, LIMITS, LedgerCase, PowerLoss, interrupt


class AdmissionTests(LedgerCase):
    def test_twenty_independent_callers_get_one_run_and_two_attempts(self):
        gate = threading.Barrier(20, timeout=40)

        def invoke(n):
            from local_ledger import Ledger
            client = Ledger()
            gate.wait()
            return client.admit(self.project, site={}, key="client", freeze_id=FREEZE,
                                candidates=["B", "A"] if n % 2 else ["A", "B"])

        with ThreadPoolExecutor(20) as pool:
            runs = set(pool.map(invoke, range(20)))
        self.assertEqual(len(runs), 1)
        run = runs.pop()
        self.assertEqual(self.db.lookup(self.project, "client"), run)
        self.assertEqual([a["candidate"] for a in self.db.attempts(run)], ["A", "B"])
        self.assertEqual(len(set(self.ids(run))), 2)
        self.assertEqual(len(self.db.events()), 2)
        self.assertEqual(self.db.reservations(), [])

    def test_canonical_key_includes_intent_freeze_and_members(self):
        from local_ledger import Conflict
        run = self.admit()
        for options in (dict(candidates=["A"]), dict(intent="retry"), dict(freeze_id="b" * 64)):
            with self.subTest(options=options), self.assertRaises(Conflict):
                self.admit(**options)
        self.assertEqual(self.admit(candidates=("B", "A")), run)
        self.assertNotEqual(self.admit(project=self.other), run)
        self.assertEqual(len(self.db.events(run_id=run)), 2)

    def test_overlap_rolls_back_the_first_insert_and_the_key(self):
        from local_ledger import Conflict
        b = self.admit("first", ["B"])
        with self.assertRaises(Conflict):
            self.admit("second")
        self.assertIsNone(self.db.lookup(self.project, "second"))
        a = self.admit("second", ["A"])
        self.assertNotEqual(a, b)
        self.assertEqual([e["candidate"] for e in self.db.events()], ["B", "A"])
        with self.assertRaises(Conflict):
            self.admit("third", ["B"])

    def test_unique_claim_is_project_scoped_even_with_different_freeze(self):
        from local_ledger import Conflict
        self.admit("first", ["A"])
        with self.assertRaises(Conflict):
            self.admit("new", ["B"], freeze_id="d" * 64)
        self.admit("new", ["B"])

    def test_overlapping_concurrent_batches_have_one_whole_winner(self):
        from local_ledger import Conflict
        gate = threading.Barrier(2, timeout=20)

        def invoke(candidates):
            gate.wait()
            try:
                return self.admit("".join(candidates), candidates)
            except Conflict:
                return None

        with ThreadPoolExecutor(2) as pool:
            winners = list(filter(None, pool.map(invoke, [("A", "B"), ("B",)])))
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(self.db.events()), len(self.ids(winners[0])))
        if len(self.ids(winners[0])) == 1:
            self.admit("A", ["A"])

    def test_unknown_candidates_malformed_sets_and_keys_do_not_claim_anything(self):
        for batch in ("AB", [], ["C"], ["a"], ["A", "A"], [None], ["../A"], [""]):
            with self.subTest(batch=batch), self.assertRaises(ValueError):
                self.admit(candidates=batch)
        for key in ("", " ", None, "a\nb", "x" * 300):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.admit(key=key)
        with self.assertRaises(ValueError):
            self.admit(intent="shell")
        self.assertEqual(self.db.events(), [])

    def test_cursor_utc_and_durable_lookup_without_access_to_project(self):
        from local_ledger import Ledger
        run = self.admit()
        self.verify.side_effect = AssertionError("lookup must not probe the project")
        db = Ledger()
        self.assertEqual(db.lookup(self.project, "client"), run)
        first, second = db.events()
        self.assertLess(first["seq"], second["seq"])
        self.assertEqual(db.events(after=first["seq"]), [second])
        self.assertEqual(first["run_id"], run)
        self.assertEqual(first["attempt_id"], self.ids(run)[0])
        self.assertEqual(datetime.fromisoformat(first["utc"]).tzinfo, timezone.utc)

    def test_lost_response_replay_does_not_depend_on_a_new_site_probe(self):
        from local_ledger import Conflict, Ledger
        with interrupt("admit.after_commit"), self.assertRaises(PowerLoss):
            self.admit()
        self.db = Ledger()
        stored = self.db.lookup(self.project, "client")
        self.verify.side_effect = AssertionError("an accepted request must not be submitted again")
        self.assertEqual(self.admit(candidates=["B", "A"]), stored)
        with self.assertRaises(Conflict):
            self.admit(freeze_id="c" * 64)
        with self.assertRaises(Conflict):
            self.admit(candidates=["B"])
        self.assertEqual(len(self.db.events()), 2)

    def test_ancestor_alias_cannot_create_an_unfindable_claim(self):
        real = self.root / "real"
        real.mkdir()
        alias = self.root / "alias"
        original = Path.resolve
        if os.name == "nt":
            def resolve(path, *args, **kwargs):
                if path == alias / "project":
                    return real / "project"
                return original(path, *args, **kwargs)
            self.enterContext(patch.object(Path, "resolve", resolve))
        else:
            alias.symlink_to(real, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "canonical"):
            self.admit(project=alias / "project")
        self.assertEqual(self.db.events(), [])

    def test_interrupted_batch_is_rolled_back_even_for_base_exception(self):
        with interrupt("admit.row"), self.assertRaises(PowerLoss):
            self.admit()
        self.assertEqual(self.db.events(), [])
        self.assertIsNone(self.db.lookup(self.project, "client"))
        self.assertEqual(len(self.ids(self.admit())), 2)


class StorageTests(LedgerCase):
    def test_missing_store_is_never_created_on_read_or_write(self):
        from local_ledger import Ledger
        self.admit()
        database = self.state / "ledger.sqlite3"
        database.rename(database.with_suffix(".saved"))
        for action in (Ledger, self.db.events, self.admit, lambda: Ledger.initialize(LIMITS)):
            with self.assertRaises((OSError, ValueError, sqlite3.Error)):
                action()
        self.assertFalse(database.exists())

    def test_empty_corrupt_or_substituted_database_fails_closed(self):
        from local_ledger import Ledger
        with patch("ledger_store._directory", return_value=self.root / "another"):
            Ledger.initialize(LIMITS)
        database = self.state / "ledger.sqlite3"
        for content in (b"", b"bad sqlite", (self.root / "another/ledger.sqlite3").read_bytes()):
            database.write_bytes(content)
            with self.assertRaises((ValueError, sqlite3.Error)):
                Ledger()
            with self.assertRaises((ValueError, sqlite3.Error)):
                self.admit()
            self.assertEqual(database.read_bytes(), content)

    def test_store_is_private_and_only_initialized_once(self):
        from local_ledger import Ledger
        with self.assertRaises(FileExistsError):
            Ledger.initialize(LIMITS)
        if os.name == "posix":
            for path in (self.state, self.state / "ledger.sqlite3"):
                old = path.stat().st_mode
                self.assertEqual(old & 0o077, 0)
                path.chmod(old | 0o040)
                with self.assertRaises(ValueError):
                    self.db.events()
                path.chmod(old)
        else:
            self.assertTrue(self.state.is_dir())
            self.assertTrue((self.state / "ledger.sqlite3").is_file())

    def test_shared_storage_is_rejected(self):
        from local_ledger import Ledger
        import ledger_store
        for kind in ("9p", "drvfs", "nfs4", "cifs"):
            with patch.object(ledger_store, "_filesystem", return_value=kind), self.assertRaises(ValueError):
                Ledger()

    def test_shared_volume_rejected_before_first_directory_is_created(self):
        from local_ledger import Ledger
        parent = self.root / "shared"
        with (patch("ledger_store._directory", return_value=parent / "state"),
              patch("ledger_store._filesystem", return_value="nfs4"),
              self.assertRaises(ValueError)):
            Ledger.initialize(LIMITS)
        self.assertFalse(parent.exists())

    def test_incompatible_schema_with_valid_header_does_not_accept_work(self):
        from local_ledger import Ledger
        with sqlite3.connect(self.state / "ledger.sqlite3") as db:
            db.execute("ALTER TABLE attempts ADD COLUMN other_schema INTEGER")
        db.close()
        for call in (Ledger, self.admit):
            with self.subTest(call=call), self.assertRaises(ValueError):
                call()
