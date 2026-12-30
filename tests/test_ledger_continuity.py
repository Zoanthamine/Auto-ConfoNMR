"""B19/B20/B22. Fresh private stores and synthetic workers only. Never open a user's database."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

import ledger_store as store
import managed_jobs as jobs
from ledger_capacity import CapacityError
from ledger_fixtures import LedgerCase, LIMITS, GIB, NOW, PowerLoss, interrupt
from local_ledger import Ledger, Conflict


def cancel(db, run, index=0):
    row = jobs.status(db, run)[index]
    jobs.cancel(db, require_fresh=True, **{k:row[k] for k in ("run_id","attempt_id","candidate","version")})


class SharedCapacity(LedgerCase):
    def exercise(self, expected):
        manager = self.db.supervise()
        runs = [self.admit(project=p) for p in (self.project,self.other)]
        attempts = [a for r in runs for a in self.ids(r)]
        barrier = threading.Barrier(len(attempts), timeout=15)
        def compete(a):
            barrier.wait()
            try:
                manager.reserve(a, **NOW)
                return a
            except CapacityError:
                return None
        with ThreadPoolExecutor(4) as pool:
            winners = set(filter(None,pool.map(compete, attempts)))
        self.assertEqual(len(winners), expected)
        pending = set(attempts) - winners
        for n,aid in enumerate(attempts):
            active = self.db.reservations()
            self.assertEqual(len(active),len(winners))
            self.assertEqual({r["attempt_id"] for r in active},winners)
            self.assertLessEqual(sum(a["budget"]["memory_bytes"] for a in active) + 4*GIB,31*GIB)
            self.assertLessEqual(sum(a["budget"]["v5"]["cores"] for a in active),8)
            chosen = sorted(winners)[0]
            with self.assertRaises(Conflict):
                manager.reserve(chosen, **NOW)
            worker = self.worker(n+1)
            manager.register(chosen, worker)
            permit = manager.grant(chosen, worker, **NOW)
            manager.simulate(chosen, worker, permit, **NOW)
            winners.remove(chosen)
            if pending:
                nxt=pending.pop()
                manager.reserve(nxt, **NOW)
                winners.add(nxt)
        charged=set()
        curve=[]
        for event in self.db.events():
            key=event["attempt_id"]
            if event["state"]=="reserved":
                self.assertNotIn(key,charged)
                charged.add(key)
            if event["state"]=="exited":
                charged.remove(key)
            n=len(charged)
            curve.append([event["seq"],event["state"],n,4*n,12*n])
            self.assertLessEqual(n,expected)
        self.assertEqual(max(x[2] for x in curve),expected)
        self.assertFalse(charged or self.db.reservations())
        print("B19_CURVE",json.dumps(curve))

    def test_default_user_limit_cannot_be_raised_by_frozen_projects(self):
        with patch("ledger_store._directory", return_value=self.root / "default"):
            self.db = Ledger.initialize(LIMITS)
            self.exercise(1)

    def test_explicit_shared_limit_and_interleaved_release(self):
        self.exercise(2)

    def test_invalid_provisioning_and_stale_volume_or_memory(self):
        for n in [True, 0, -1, 9, "2"]:
            with self.assertRaises(ValueError):
                Ledger.initialize(LIMITS, max_groups=n)
        a = self.ids(self.admit())[0]
        manager=self.db.supervise()
        costs={"scratch":("s",10), "vhdx":("d",20), "output":("d",30)}
        for free,limits in [({"d":49,"s":10}, LIMITS),({"d":50,"s":9},LIMITS),
                            ({"d":50},LIMITS),({"d":50,"s":10},dict(LIMITS,available_bytes=15*GIB)),
                            ({"d":50,"s":10},dict(LIMITS,affinity_cores=3))]:
            with self.assertRaises(CapacityError):
                manager.reserve(a, site={}, costs=costs, observation=dict(limits=limits, free=free))
            self.assertEqual(self.db.reservations(), [])
        manager.reserve(a,site={},costs=costs,observation=dict(limits=LIMITS,free={"d":50,"s":10}))
        self.assertEqual(self.db.reservations()[0]["volumes"],{"d":50,"s":10})

    @unittest.skipUnless(sys.platform == "linux", "Requires a Linux filesystem")
    def test_read_only_and_missing_mount(self):
        import managed_resources
        self.project.mkdir()
        self.other.mkdir()
        snapshot=dict(project=str(self.project),scratch=str(self.other))
        with patch("os.access",return_value=False), self.assertRaisesRegex(ValueError,"read-only"):
            managed_resources.costs(snapshot,output_bytes=2,scratch_bytes=4)
        snapshot["scratch"]=str(self.root/"never-mounted")
        with self.assertRaises(FileNotFoundError):
            managed_resources.costs(snapshot,output_bytes=2,scratch_bytes=4)
        self.assertFalse((self.project/"results").exists())


class Races(LedgerCase):
    def test_dispatch_cancel_race_never_consumes_queued_and_never_releases_peer(self):
        first, second = [self.admit(project=p) for p in (self.project,self.other)]
        manager=self.db.supervise()
        target, peer = [self.ids(r)[0] for r in (first,second)]
        manager.reserve(peer,**NOW)
        observed=jobs.status(self.db,first)[0]
        fence=threading.Barrier(2,timeout=15)
        def dispatch():
            fence.wait()
            try:
                manager.reserve(target,**NOW)
                return "reserved"
            except Conflict:
                return "exited"
        with ThreadPoolExecutor(1) as pool:
            task=pool.submit(dispatch)
            fence.wait()
            try:
                jobs.cancel(self.db,**{k:observed[k] for k in ("candidate","attempt_id","version","run_id")})
            except Conflict:
                self.assertEqual(task.result(),"reserved")
                cancel(self.db,first)
        self.assertFalse(jobs.status(self.db,first)[0]["receipt"]["started"])
        with self.assertRaises(Conflict):
            cancel(self.db,first)
        self.assertEqual([r["attempt_id"] for r in self.db.reservations()],[peer])
        self.assertEqual(Ledger().lookup(self.project,"client"),first)
        self.assertEqual(Ledger().lookup(self.other,"client"),second)
        cancel(self.db,second)
        self.assertFalse(self.db.reservations())

    @unittest.skipUnless(sys.platform=="linux","Short Linux processes and detached descendant")
    def test_reconnect_cancel_one_tree_peer_reaches_natural_exit(self):
        first,second=[self.admit(project=p,candidates=["A"]) for p in (self.project,self.other)]
        # Two real process trees, one ledger, different working directories.
        peer_root=self.root/"peer"
        target_root=self.root/"target"
        target_root.mkdir()
        peer_root.mkdir()
        self.db.supervise()
        def start(cwd,key):
            return subprocess.Popen([sys.executable,"-IB",str(Path(__file__).with_name("managed_ledger_case.py")),key,"sibling"],
                cwd=cwd,start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL)
        current=start(target_root,first)
        peer=start(peer_root,second)
        try:
            deadline=time.monotonic()+10
            while not all((p/"ready").exists() for p in (target_root,peer_root)):
                self.assertLess(time.monotonic(),deadline)
                self.assertIsNone(current.poll())
                self.assertIsNone(peer.poll())
                time.sleep(.01)
            self.assertEqual(len(self.db.reservations()),2)
            cancel(Ledger(),first)
            self.assertEqual(current.wait(timeout=9),0)
            self.assertIsNone(peer.poll())
            self.assertEqual(jobs.status(self.db,first)[0]["outcome"],"cancelled")
            self.assertEqual(jobs.status(self.db,second)[0]["state"],"consumed")
            self.assertEqual(len(self.db.reservations()),1)
            (peer_root/"done").touch()
            self.assertEqual(peer.wait(timeout=9),0)
            state=jobs.status(self.db,second)[0]
            # The synthetic process exited normally. Without the V5 child
            # handshake this must not count as a verified chemistry attempt.
            self.assertEqual(state["receipt"]["returncode"],0)
            self.assertFalse(state["receipt"]["v5_authorized"])
            self.assertEqual(state["outcome"],"failed")
            self.assertFalse(state["receipt"]["signals"])
            self.assertFalse(self.db.reservations())
            print("B20_TREES charges 2->1->0 cancelled 1 peer_exit 0 peer_signals 0")
        finally:
            for path in (target_root,peer_root):
                (path/"done").touch()
            current.wait(timeout=10)
            peer.wait(timeout=10)


class Migration(LedgerCase):
    def copy(self,source):
        backup=source.backup()
        receipt=json.loads((backup/"receipt.json").read_bytes())
        file=backup/"history.sqlite3"
        self.assertEqual(hashlib.sha256(file.read_bytes()).hexdigest(),receipt["sha256"])
        self.assertEqual(receipt["instance"],source._store.instance)
        self.assertEqual(receipt["owner"],source.owner)
        # Only the disposable fixture can select an alternate database root.
        root=backup/"exercise"
        root.mkdir(mode=0o700)
        shutil.copy(file,root/"ledger.sqlite3")
        shutil.copy(source._store.marker,root/"instance")
        with patch("ledger_store._directory",return_value=root):
            return Ledger()

    def test_quiescent_copies_and_interrupted_upgrade(self):
        for schema in (1,2,3):
            with self.subTest(schema=schema), patch.object(store,"_directory",return_value=self.root/str(schema)):
                with patch.object(store,"VERSION",schema):
                    live=Ledger.initialize(LIMITS)
                run=live.admit(self.project,key="zero",candidates=["A"],site={},freeze_id="a"*64)
                m=live.supervise()
                a=live.attempts(run)[0]["attempt_id"]
                w=self.worker()
                m.reserve(a,**NOW)
                m.register(a,w)
                m.simulate(a,w,m.grant(a,w,**NOW),**NOW)
                before=live._store.path.read_bytes()
                baseline=live.events()
                copy=self.copy(live)
                if schema!=3:
                    with interrupt("upgrade.before_commit"),self.assertRaises(PowerLoss):
                        jobs.upgrade(copy)
                    with copy._store.transaction() as db:
                        self.assertEqual(store.version(db),schema)
                jobs.upgrade(copy)
                jobs.upgrade(copy)
                with copy._store.transaction() as db, live._store.transaction() as old:
                    self.assertEqual(store.version(db),3)
                    self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
                    self.assertEqual(tuple(db.execute("SELECT * FROM pool").fetchone()),
                                     tuple(old.execute("SELECT * FROM pool").fetchone()))
                self.assertEqual(copy.events(),baseline)
                self.assertEqual(copy.lookup(self.project,"zero"),run)
                self.assertEqual(copy.attempts(run)[0]["attempt_id"],a)
                self.assertEqual(live._store.path.read_bytes(),before)
                print("B22_COPY",schema,len(baseline),"v3")

    def test_active_and_uncertain_never_upgraded_or_restored(self):
        for version in (1,2):
            with patch("ledger_store._directory",return_value=self.root/str(version)):
                with patch("ledger_store.VERSION",version):
                    self.db=Ledger.initialize(LIMITS)
                run=self.admit()
                self.db.supervise().reserve(self.ids(run)[0],**NOW)
                for uncertain in (False,True):
                    if uncertain:
                        self.db.supervise()
                    copy=self.copy(self.db)
                    if version==1:
                        jobs.upgrade(copy)
                    with self.assertRaisesRegex(ValueError,"Drain"):
                        jobs.upgrade(copy)
                    with copy._store.transaction() as db:
                        self.assertEqual(store.version(db),2)
                    self.assertEqual(copy.reservations(),self.db.reservations())
                    self.assertEqual(copy.reservations()[0]["uncertain"],uncertain)
                    self.assertEqual(copy.events(),self.db.events())

    def test_no_receipt_on_interruption_and_no_write_port_on_reader(self):
        with interrupt("backup.before_receipt"), self.assertRaises(PowerLoss):
            self.db.backup()
        self.assertFalse(list(self.state.glob("backup-*/receipt.json")))
        with self.assertRaises(ValueError):
            Ledger(read_only=True).backup()
        self.assertEqual(self.db.events(),[])
