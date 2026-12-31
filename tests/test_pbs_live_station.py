"""Offline integration. Real freeze, real rendering, no scientific processes or queue."""
import base64
import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from rdkit import Chem
from rdkit.Chem import AllChem

from pbs_live_status import observe
from pbs_material import bundle, describe, material
from pbs_qstat import JobState
from pbs_station import Station
from simlab.project_flow import private_site


def fixture():
    mol = Chem.AddHs(Chem.MolFromSmiles("CO"))
    AllChem.EmbedMolecule(mol, randomSeed=123)
    return (Chem.MolToMolBlock(mol) + "$$$$\n").encode()


class Structure(unittest.TestCase):
    def test_projection(self):
        sdf = fixture()
        spec, data = describe(sdf.replace(b"\n", b"\r\n"), "Methanol", "quick", 0)
        self.assertEqual(data, sdf)
        self.assertEqual(material(bundle(spec, data)), (sdf, 6))
        for invalid in (sdf * 2, sdf[:-5], sdf.replace(b"$$$$", b"> <Property>\nvalue\n\n$$$$"),
                        Chem.MolToMolBlock(Chem.MolFromSmiles("CO")).encode() + b"$$$$\n"):
            self.assertRaises(ValueError, material, invalid)


class PrivateSite(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src = self.root / "src"
        (self.src / "config").mkdir(parents=True)
        target = private_site(self.root)
        raw = target.config.read_bytes()
        config = self.src / "config/cluster.json"
        config.write_bytes(raw)
        config.chmod(0o600)
        self.spec, self.data = describe(fixture(), "Sample", "quick", 0)
        self.policy = dict(expires=int(time.time()) + 3600, site_sha256=sha256(raw).hexdigest(),
                           input_sha256=[self.spec["sha256"]], modes=["quick", "refine"],
                           options=[dict(cores=4, memory_gb=12, maxcore=2048)], node_gib=32,
                           storage_verified=True, scheduler_verified=True,
                           orca_wrapper_verified=True, orca_use_authorized=True)
        self.install(self.policy)
        # Only the station has POSIX ownership. Never fake project file integrity.
        if os.name == "nt":
            self.enterContext(patch("pbs_site_policy.private"))
            self.enterContext(patch("pbs_station.private"))
        self.enterContext(patch("pbs_station.available"))
        self.enterContext(patch("pbs_station.pbs_scheduler.guard"))
        self.preflight = self.enterContext(patch("pbs_station.preflight", side_effect=self.dry))
        from project_console import submit
        self.console = submit
        self.submit = self.enterContext(patch("pbs_station.pc.submit", side_effect=ConnectionError))
        self.station = self.open()
        self.request = dict(seal=self.station.handle("connect", {})["seal"], spec=self.spec)

    def open(self):
        return Station(self.src, getpass.getuser(), "runtime")

    def install(self, policy):
        path = self.root / "pbs-wizard.json"
        path.write_text(json.dumps(policy), encoding="utf8")
        path.chmod(0o600)

    @staticmethod
    def dry(p, *args):
        from pbs_preflight import inventory
        files = inventory(p)[1] if os.name != "nt" else {}
        return dict(files=files, scientific={}, crest={})

    def create(self):
        v = self.station.handle("preview", self.request)
        self.assertEqual(v["stage"], "review")
        self.assertFalse(list(self.root.glob(".pbs-wizard-*")))
        req = dict(self.request, proof=v["proof"], data=base64.b64encode(self.data).decode())
        if os.name == "nt":
            # A real station checks LF on Linux, Windows native project.ini may use CRLF.
            self.enterContext(patch("pbs_station.inventory", return_value=([], {})))
        r = self.station.handle("create", req)
        self.assertEqual(r["stage"], "frozen")
        self.assertRaises(PermissionError, self.station.handle, "create", req)
        self.assertEqual(self.open().handle("preview", self.request), r)
        return dict(self.request, proof=r["proof"])

    def test_lost_submit_never_repeats_even_after_reconnect(self):
        req = self.create()
        self.assertRaises(PermissionError, self.station.handle, "submit", dict(req, proof="a"*64))
        self.assertRaises(ConnectionError, self.station.handle, "submit", req)
        fresh = self.open()
        for action in ("preview", "status"):
            pending = fresh.handle(action, self.request)
            self.assertEqual(pending["stage"], "unknown")
            self.assertEqual(pending["proof"], req["proof"])
        self.assertRaises(PermissionError, fresh.handle, "submit", req)
        with self.assertRaises(PermissionError):
            fresh.handle("preview", dict(self.request, spec=dict(self.spec, candidate="Changed")))
        self.submit.assert_called_once()
        plan = self.submit.call_args.kwargs["confirmation"]
        self.assertEqual((plan["sequence"], plan["groups"]), (0, [["Sample"]]))

    def test_frozen_files_and_policy_rechecked(self):
        self.spec["mode"] = "refine"
        request = self.create()
        p, = self.root.glob("p-*")
        self.assertTrue((p / "preflight.json").is_file())
        (p / "project.ini").write_bytes(b"changed")
        self.assertRaises(ValueError, self.station.handle, "submit", request)
        self.install(dict(self.policy, expires=0))
        self.assertRaises(ValueError, self.open)
        self.submit.assert_not_called()

    def check_maxcore(self, mb):
        from pbs_preflight import _decks
        self.spec["mode"] = "refine"
        self.install(dict(self.policy, node_gib=24, options=[dict(cores=2, memory_gb=12, maxcore=mb)]))
        self.station = self.open()
        self.request.update(seal=self.station.handle("connect", {})["seal"])
        def decks(p, *args):
            cfg = json.loads((p/"job.json").read_bytes())
            self.assertEqual(cfg["orca_maxcore_mb"], mb)
            for path in (p/"参数预览").glob("*.inp"):
                if os.name == "nt":
                    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
                expected = min(3000, mb) if path.name.endswith("_fast.inp") else mb
                self.assertIn(f"%maxcore {expected}\n", path.read_text(encoding="utf8"))
            _decks(p, cfg)
            return self.dry(p)
        self.preflight.side_effect = decks
        self.create()
        self.submit.assert_not_called()

    def test_refine_3000(self):
        self.check_maxcore(3000)

    def test_refine_4000(self):
        self.check_maxcore(4000)

    def test_invalid_budget_before_claim(self):
        self.install(dict(self.policy, options=[dict(cores=2, memory_gb=8, maxcore=4000)]))
        self.assertRaises(ValueError, self.open)
        self.assertFalse(list(self.root.glob(".pbs-wizard-*")))
        self.submit.assert_not_called()

    def test_failure_leaves_claim_without_submit(self):
        self.preflight.side_effect = ValueError
        self.assertRaises(ValueError, self.create)
        self.assertEqual(self.open().handle("preview", self.request)["stage"], "blocked")
        self.submit.assert_not_called()

    def test_console_handoff_uses_the_frozen_helper(self):
        self.check_handoff()

    def test_refine_console_handoff_preserves_frozen_config(self):
        self.spec["mode"] = "refine"
        self.check_handoff()

    def check_handoff(self):
        # Run the actual console and gate, stopping immediately before dispatch.
        # A helper in the installation root cannot load the project's runtime.
        request = self.create()
        with (patch("pbs_station.pc.submit", self.console),
              patch("pbs_station.pbs_scheduler.dispatch", side_effect=ConnectionError) as dispatch):
            self.assertRaises(ConnectionError, self.station.handle, "submit", request)
        project, helper, plan, _ = dispatch.call_args.args
        self.assertEqual(helper, project / "workflow/submit.sh")
        self.assertTrue((helper.parent / "cluster_runtime.sh").is_file())
        self.assertEqual(plan["groups"], [["Sample"]])
        from pbs_receipts import digest
        job = (project / "job.json").read_bytes()
        freeze = json.loads((project / "pbs-freeze.json").read_bytes())
        self.assertEqual(sha256(job).hexdigest(), freeze["config_sha256"])
        self.assertEqual(plan["settings"], digest(json.loads(job)))

    def test_reject_unapproved_or_extra_fields(self):
        for field in (dict(spec=dict(self.spec, sha256="e"*64)), dict(job="123"), dict(proof="b"*64),
                      dict(seal="d"*64), dict(argv=["-q", "other"])):
            self.assertRaises(PermissionError, self.station.handle, "preview", {**self.request, **field})
        self.assertRaises(PermissionError, self.station.handle, "cancel", {})
        self.install(dict(self.policy, orca_use_authorized=False))
        self.assertRaises(PermissionError, self.open)
        self.assertFalse(list(self.root.glob(".pbs-wizard-*")))


class Evidence(unittest.TestCase):
    def test_terminal_requires_exit_and_output(self):
        from types import SimpleNamespace
        p = Path("unused")
        plan = dict(owner=dict(user="me"), scheduler=["-q", "pub_cpu"])
        ids = "Job Id: 123.test\n    Job_Owner = me@test\n    queue = pub_cpu\n    job_state = C\n"
        with (patch("pbs_live_status.accepted", return_value="123.test"),
              patch("pbs_live_status._report") as report,
              patch("pbs_live_status.pbs_scheduler.query_job") as query):
            def result(state, data):
                query.return_value = state, SimpleNamespace(stdout=data)
                return observe(p, {}, plan, "a"*64)["stage"]
            report.return_value = (7, 2)
            self.assertEqual(result(JobState.MISSING, ""), "missing")
            self.assertEqual(result(JobState.TERMINAL, ids), "unknown")
            self.assertEqual(result(JobState.TERMINAL, ids+"    exit_status = 1\n"), "failed")
            ok = ids+"    exit_status = 0\n"
            self.assertEqual(result(JobState.TERMINAL, ok), "complete")
            with patch("pbs_live_status.pbs_scheduler.torque_queues", return_value=("workers",)):
                routed = ok.replace("queue = pub_cpu", "queue = workers") + "    Variable_List = PBS_O_QUEUE=pub_cpu"
                self.assertEqual(result(JobState.TERMINAL, routed), "complete")
                self.assertRaises(PermissionError, result, JobState.TERMINAL, ok)
                self.assertRaises(PermissionError, result, JobState.TERMINAL, routed + ",\n        PBS_O_QUEUE=other")
                queued = ids.replace("state = C", "state = Q")
                self.assertEqual(result(JobState.ACTIVE, queued), "queued")
            self.assertRaises(PermissionError, result, JobState.TERMINAL, ok.replace("me@", "other@"))
            report.side_effect = ValueError
            self.assertEqual(result(JobState.TERMINAL, ok), "unknown")
            report.side_effect = FileNotFoundError("receipt.json")
            self.assertEqual(result(JobState.TERMINAL, ok), "awaiting")
            self.assertEqual(result(JobState.MISSING, ""), "missing")
            wrapped = ValueError("missing dependency")
            wrapped.__cause__ = FileNotFoundError("latest.json")
            report.side_effect = wrapped
            self.assertEqual(result(JobState.TERMINAL, ok), "awaiting")
            report.side_effect = None
            self.assertEqual(result(JobState.TERMINAL, ok), "complete")

    def test_refine_receipt_must_be_visible_and_linked(self):
        from pbs_live_status import _science
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        p = Path(tmp).resolve()
        work = p / "过程文件/Sample"
        data = work / "conformers/c0001/nmrNMR_fast"
        data.mkdir(parents=True)
        (p / "job.json").write_text('{"methods":["NMR_fast"]}', encoding="utf8")
        row = dict(id="c0001", geometry=[], nmr={"NMR_fast": str(data / "nmr.log")})
        result = dict(nmr_ids=["c0001"], dft_selected=1, records=[row], candidate="Sample")
        spec = dict(mode="refine", candidate="Sample")
        with patch("pbs_live_status.orca7.read") as parser:
            for name in ("nmr.inp", "nmr.log", "receipt.json"):
                self.assertRaises((FileNotFoundError, ValueError), _science, p, work, spec, result)
                (data / name).write_text("fixture", encoding="utf8")
            parser.assert_not_called()
            _science(p, work, spec, result)
            parser.assert_called_once_with(data / "nmr.log", {"methods":["NMR_fast"]}, "NMR_fast", [])
            row["nmr"]["NMR_fast"] = str(p / "foreign.log")
            self.assertRaises(PermissionError, _science, p, work, spec, result)
            parser.assert_called_once()
