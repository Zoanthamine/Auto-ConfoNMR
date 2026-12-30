"""A11. Contract tests use only private stores, fixture channels and simulated queues."""
import hashlib
import json
from datetime import datetime
from unittest.mock import patch
import unittest

from ledger_fixtures import FREEZE, LIMITS, NOW, PowerLoss, interrupt
import ledger_store
import local_ledger
import managed_jobs
from managed_contract import ChannelError
from pbs_receipts import digest
from pbs_wizard import Wizard
from simlab.job_port import JobPort, window
from simlab.queue import open_queue
from simlab.wizard_flow import Simulation
from studio_engine import Engine
from test_managed_service import engine
from test_studio_engine import call, subject
import test_wsl_jobs as fixtures


class FilePort(JobPort):
    """Replace the SQLite witness with an independent, write-once receipt per ticket.

    Keep the same S03 queue, status transport and node simulator. The client must
    neither need to know which journal is mounted nor infer a receipt from qstat.
    """
    def __init__(self, directory, queue, authorize):
        super().__init__(queue, authorize=authorize)
        self.directory = directory
        self.directory.mkdir()

    def path(self, ticket):
        return self.directory / (digest(ticket.token) + ".json")

    def submit(self, ticket, resources):
        self._check(ticket, "submit")
        reply = self.q.qsub(ticket.candidates, site=self.site, user=self.user,
                            name=ticket.token, queue=ticket.queue)
        records = [r for r in self.q.accepted() if r["name"] == ticket.token]
        if len(records) == 1:
            with self.path(ticket).open("x", encoding="utf8") as stream:
                json.dump(records[0], stream, sort_keys=True)
        return reply

    def receipt(self, ticket):
        self._check(ticket, "status")
        try:
            record = json.loads(self.path(ticket).read_bytes())
        except FileNotFoundError:
            return None
        expected = [r for r in self.q.accepted() if r["name"] == ticket.token]
        if (expected != [record] or record["site"] != ticket.site or record["user"] != ticket.account
                or record["queue"] != ticket.queue or record["candidates"] != list(ticket.candidates)):
            raise ValueError("Mismatched registration")
        return dict(ticket=ticket.token, job_id=record["job_id"], accepted_at=record["tick"])


class FileSimulation(Simulation):
    def jobs_for(self, op, site, resources, batch_size):
        self.queue = self.enter_context(open_queue())
        port = FilePort(self.root / "receipts", self.queue, site.authorize)
        self.jobs = window(op.project, port, verify=op.verify, resources=resources,
                           batch_size=batch_size, queue=resources["queue"])
        if self.lost:
            self.queue.inject(2, "lost")
        return self.jobs


def trajectory(label, values):
    print("A11 " + label + " " + json.dumps(values, sort_keys=True))


class PBSContracts(unittest.TestCase):
    def exercise(self, factory, case):
        scope = "none" if case == "restricted" else "derived"
        with factory(scope=scope, lost=case == "lost", interrupt=case == "lost") as sim:
            self.assertIs(type(sim.wizard), Wizard)
            for action in ("connect", "preview", "freeze"):
                sim.step(action)
            self.assertEqual(sim.queue.events(), [])
            self.assertEqual(sim.wizard.view()["groups"], [["A", "B"], ["C", "D"], ["E"]])
            if case == "refused":
                sim.jobs.port.grants.discard("submit")
                with self.assertRaises(PermissionError):
                    sim.step("submit")
                self.assertFalse(sim.queue.accepted())
                return dict(actions=["connect", "preview", "freeze", "refused"], submissions=0)
            after = sim.step("submit")
            if case == "lost":
                self.assertEqual(after["counts"]["unknown"], 1)
                self.assertEqual(len(sim.queue.accepted()), 2)
                sim.step("logout")
                sim.step("offline")
                self.assertEqual(sim.step("reconcile")["groups"], [["E"]])
                sim.step("submit")
            self.assertEqual(len(sim.queue.accepted()), 3)
            if case == "cancel":
                sim.step("cancel-preview", index=1)
                sim.step("cancel")
            sim.complete()
            sim.step("refresh")
            if case != "cancel":
                sim.step("publish")
                if case == "lost":
                    sim.step("resume")
                if case == "restricted":
                    self.assertEqual(sim.lab.bytes, 0)
                    with self.assertRaises(PermissionError):
                        sim.wizard.offline()
                else:
                    self.assertTrue(sim.wizard.offline())
                    self.assertEqual(sim.lab.bytes, 665273)
            self.assertEqual([r["candidates"] for r in sim.queue.accepted()], [["A", "B"], ["C", "D"], ["E"]])
            commands = [e["command"] for e in sim.queue.events()]
            self.assertEqual(commands.count("qsub"), 3)
            self.assertEqual(commands.count("qdel"), int(case == "cancel"))
            self.assertIn("qstat", commands)
            return dict(actions=[e["action"] for e in sim.events], submissions=3, bytes=sim.lab.bytes,
                        cancels=commands.count("qdel"), nodes=len(sim.nodes), stage=sim.wizard.view()["step"])

    def compare(self, case):
        results = [self.exercise(factory, case) for factory in (Simulation, FileSimulation)]
        self.assertEqual(*results)
        trajectory("pbs-" + case, results)

    def test_pbs_replacement_lost(self):
        self.compare("lost")

    def test_pbs_replacement_cancel(self):
        self.compare("cancel")

    def test_pbs_replacement_restricted(self):
        self.compare("restricted")

    def test_pbs_replacement_refused(self):
        self.compare("refused")

    def test_missing_witness_never_transfers_ownership(self):
        with FileSimulation(lost=True) as sim:
            for action in ("connect", "preview", "freeze", "submit"):
                sim.step(action)
            records = list(sim.jobs.port.directory.glob("*.json"))
            self.assertEqual(len(records), 2)
            for path in records:
                if json.loads(path.read_bytes())["candidates"] == ["C", "D"]:
                    path.unlink()
            for action in ("logout", "offline", "reconcile"):
                sim.step(action)
            self.assertEqual(sim.wizard.view()["counts"]["unknown"], 1)
            with self.assertRaises(PermissionError):
                sim.step("submit")
            self.assertEqual(len(sim.queue.accepted()), 2)


class LocalContracts(fixtures.Boundary):
    def setUp(self):
        super().setUp()
        self.launch = self.enterContext(patch("managed_host.launch"))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("no real process")))
        self.enterContext(patch("local_project._read_record", return_value=dict(
            root=str(self.project), site=self.site["id"], backend="local", freeze_id=FREEZE)))

    def test_bound_port_survives_change_and_reconnect(self):
        local = engine(self.site)
        remote = engine(None, channel=self.channel)
        self.assertIs(type(local), Engine)
        self.assertIs(type(remote), Engine)
        # The old handle remains bound. New connections may change transport,
        # but not ledger owner, request, instance or an already committed claim.
        first = call(local, "admit", candidates=["A", "B"])
        aid = first["attempts"][0]["attempt_id"]
        self.db.supervise().reserve(aid, **NOW)
        current = call(remote, "query", first)
        self.assertTrue(self.process.calls)
        sent = len(self.process.calls)
        refreshed = call(local, "query", first)
        self.assertGreaterEqual(datetime.fromisoformat(refreshed.pop("confirmed_utc")),
                                datetime.fromisoformat(current.pop("confirmed_utc")))
        self.assertEqual(refreshed, current)
        self.assertEqual(len(self.process.calls), sent)
        again = call(remote, "admit", candidates=["A", "B"])
        self.assertEqual(again["attempts"], current["attempts"])
        self.assertEqual(again["run_id"], first["run_id"])
        self.assertEqual(len(self.db.reservations()), 1)
        self.launch.assert_called_once()
        with self.assertRaises(ChannelError):
            call(remote, "query", dict(first, instance="0"*32))
        self.launch.assert_called_once()
        trajectory("inflight", dict(attempts=len(again["attempts"]), reservations=1, launches=1))

    def test_unknown_after_commit_does_not_relaunch(self):
        with interrupt("admit.after_commit"), self.assertRaises(PowerLoss):
            call(engine(self.site), "admit", candidates=["A", "B"])
        view = call(engine(None, channel=self.channel), "query")
        count = len(self.db.events())
        for target in (engine(self.site), engine(None, channel=self.channel)):
            again = call(target, "admit", candidates=["A", "B"])
            self.assertEqual(again["attempts"], view["attempts"])
            self.assertEqual(again["run_id"], view["run_id"])
            with self.assertRaises(ChannelError):
                call(target, "admit", candidates=["A", "B"], key="new")
        self.assertEqual(len(self.db.events()), count)
        self.launch.assert_not_called()
        trajectory("unknown", dict(attempts=len(view["attempts"]), events=count, launches=0))

    def test_second_entry_can_only_cancel_the_registered_attempt(self):
        first = call(engine(self.site), "admit", candidates=["A", "B"])
        other = engine(None, channel=self.channel)
        a = subject(first["attempts"][0])
        with self.assertRaises(ChannelError):
            call(other, "cancel", first, **dict(a, version=a["version"] + 1))
        cancelled = call(other, "cancel", first, **a)
        self.assertEqual(cancelled["attempts"], call(engine(self.site), "query")["attempts"])
        self.assertEqual(cancelled["attempts"][0]["outcome"], "cancelled")
        self.launch.assert_called_once()


class Rollback(fixtures.LedgerCase):
    def test_preserve_reader_and_backup_on_power_loss(self):
        # Each database below is created for this test, never a live user ledger.
        with patch.object(ledger_store, "_directory", return_value=self.root / "v2"):
            with patch.object(ledger_store, "VERSION", 2):
                old = local_ledger.Ledger.initialize(LIMITS)
            backup = old.backup()
            copy = backup / "history.sqlite3"
            receipt = (backup / "receipt.json").read_bytes()
            original = old._store.path.read_bytes()
            with interrupt("upgrade.before_commit"), self.assertRaises(PowerLoss):
                managed_jobs.upgrade(old)
            self.assertEqual(original, old._store.path.read_bytes())
            self.assertEqual((backup / "receipt.json").read_bytes(), receipt)
            self.assertEqual(json.loads(receipt)["sha256"], hashlib.sha256(copy.read_bytes()).hexdigest())
            reader = local_ledger.Ledger(read_only=True)
            self.assertEqual(reader.events(), [])
            with reader._store.transaction() as db:
                self.assertEqual(ledger_store.version(db), 2)
            managed_jobs.upgrade(old)
            with old._store.transaction() as db:
                self.assertEqual(ledger_store.version(db), 3)
            self.assertEqual(json.loads(receipt)["sha256"], hashlib.sha256(copy.read_bytes()).hexdigest())
            trajectory("upgrade", dict(before=2, after_loss=2, after_restart=3, backup_intact=True))
