"""No network or scheduler. Review and confirmation are separate decisions."""
import copy
import hashlib
import json
import unittest

from pbs_access import Registration
from pbs_live_contract import ProjectSession, registration


SHA = "a" * 64
REG = Registration("lab", "operator", (SHA,), "test", require_mfa=False)
MATERIAL = b"reviewed structure"
SPEC = dict(candidate="Test", mode="quick", preset=0, atoms=15, size=len(MATERIAL),
            sha256=hashlib.sha256(MATERIAL).hexdigest())
GRANT = dict(seal=SHA, ttl=300, publication="reserved", modes=["quick", "refine"],
             options=[dict(cores=2, memory_gb=8, maxcore=3000)], node_gib=16,
             walltime="00:20:00", template="nodes")


class Decisions(unittest.TestCase):
    def setUp(self):
        self.now = 5
        self.calls = []
        self.events = dict(preview="review", create="frozen", submit="accepted", status="running")
        def call(op, **kwargs):
            self.calls.append((op, kwargs))
            if op == "connect":
                return copy.deepcopy(GRANT)
            stage = self.events[op]
            if isinstance(stage, Exception):
                raise stage
            return dict(stage=stage, proof="b"*64, files=1 if stage == "complete" else 0, attachments=0)
        self.model = ProjectSession(REG, lambda: self.now, call)
        self.model.act("connect", 0)

    def next(self, action, **kwargs):
        return self.model.act(action, self.model.view()["revision"], **kwargs)

    def preview(self):
        return self.next("preview", spec=SPEC, data=MATERIAL)

    def test_service_matches_inspection(self):
        from pbs_gateway import select_service
        for login, server in ((None, ""), ("login-a", ""), ("login-a", "explicit")):
            env = {"PBS_SERVER": login} if login else {}
            select_service(env, server)
            self.assertEqual(env.get("PBS_SERVER"), server or None)

    def test_site_walltime_keeps_exact_budget_and_short_session(self):
        from pathlib import Path
        from pbs_live_contract import preview_resources
        example = json.loads((Path(__file__).resolve().parents[1] / "config/cluster.example.json").read_bytes())
        for value in ("24:00:00", "24:01:00", example["scheduler"]["walltime"], "00:00:01"):
            grant = registration(dict(GRANT, walltime=value))
            budget = preview_resources(grant, 0)
            self.assertEqual(budget["argv"][-1], "walltime=" + value)
            self.assertEqual(grant["ttl"], GRANT["ttl"])
            if value == "72:00:00":
                self.assertEqual(budget["core_hours"], 144)
        for value in ("00:00:00", "24:60:00", "72:00:61", "1:00:00 -q other"):
            self.assertRaises(ValueError, registration, dict(GRANT, walltime=value))
        self.assertEqual(len(self.calls), 1)

    def test_unfinished_project_needs_reconnect_not_status(self):
        self.events.update(preview="blocked", status="blocked")
        initial = self.preview()
        self.assertEqual(initial["step"], "blocked")
        self.assertEqual(initial["receipt"], "b"*12)
        self.assertIsNone(self.model.frozen_proof)
        for op in ("status", "status", "submit", "create"):
            self.assertRaises(PermissionError, self.next, op, confirmed=True)
            self.assertEqual(self.model.view(), initial)
        self.assertEqual([op for op, _ in self.calls], ["connect", "preview"])
        self.next("logout")
        self.next("connect")
        self.assertEqual(self.preview()["step"], "blocked")
        self.now += GRANT["ttl"] + 1
        expired = self.model.view()
        self.assertEqual(expired["step"], "expired")
        self.assertNotIn("receipt", expired)
        self.assertRaises(PermissionError, self.next, "status")
        self.events["preview"] = "frozen"
        self.next("connect")
        self.assertEqual(self.preview()["step"], "frozen")
        self.assertEqual(self.model.frozen_proof, "b"*64)
        self.assertEqual([op for op, _ in self.calls], ["connect", "preview"] * 3)

    def test_frozen_proof_survives_wrong_ack_and_repeated_refresh(self):
        self.preview()
        self.next("create")
        def wrong(op, **kw):
            self.calls.append((op,kw))
            return dict(stage="complete" if op=="status" else "accepted", proof="c"*64,
                        files=int(op=="status"), attachments=0)
        original, self.model.call = self.model.call, wrong
        for op in ("submit","status","status"):
            v = self.next(op, confirmed=True)
            self.assertEqual((v["step"], v["receipt"]), ("unknown", "b"*12))
            self.assertNotIn("files", v)
        self.assertRaises(PermissionError, self.next, "submit", confirmed=True)
        self.model.call = original
        self.events["status"] = "complete"
        self.assertEqual(self.next("status")["step"], "complete")
        self.assertEqual(sum(a == "submit" for a, _ in self.calls), 1)
        self.next("logout")
        self.assertIsNone(self.model.frozen_proof)
        self.next("connect")
        self.events["preview"] = "complete"
        self.assertEqual(self.preview()["receipt"], "b"*12)
        self.assertEqual(self.next("status")["step"], "complete")
        self.now += 901
        self.assertEqual(self.model.view()["step"], "expired")
        self.assertIsNone(self.model.frozen_proof)

    def test_review_create_confirm_status(self):
        view = self.preview()
        self.assertEqual(view["step"], "review")
        self.assertAlmostEqual(view["resources"]["core_hours"], 2/3)
        self.assertNotIn("data",self.calls[-1][1])
        self.assertNotIn(SPEC["sha256"], json.dumps(view))
        frozen = self.next("create")
        self.assertEqual(frozen["step"], "frozen")
        self.assertEqual(self.calls[-1][1]["data"], MATERIAL)
        self.assertEqual(self.next("submit", confirmed=True)["step"], "accepted")
        self.assertNotIn("data", self.calls[-1][1])
        self.assertEqual(self.next("status")["step"], "running")
        self.assertEqual([x[0] for x in self.calls],["connect","preview","create","submit","status"])

    def test_double_click_unchecked_and_stale_rejected(self):
        review = self.preview()
        self.assertRaises(PermissionError, self.next,"submit",confirmed=True)
        self.next("create")
        self.assertRaises(PermissionError,self.next,"submit")
        self.assertRaises(ValueError,self.model.act,"submit",review["revision"],confirmed=True)
        v = self.model.view()
        self.next("submit",confirmed=True)
        self.assertRaises(ValueError,self.model.act,"submit",v["revision"],confirmed=True)
        self.assertRaises(PermissionError,self.next,"submit",confirmed=True)
        self.assertEqual([a for a,k in self.calls].count("submit"),1)

    def test_lost_response_cannot_repeat_and_only_rechecks(self):
        self.preview()
        self.next("create")
        self.events["submit"] = ConnectionError("private site diagnostic")
        view=self.next("submit", confirmed=True)
        self.assertEqual(view["step"],"unknown")
        self.assertNotIn("private site",json.dumps(view))
        self.assertRaises(PermissionError,self.next,"submit",confirmed=True)
        self.assertEqual(self.next("status")["step"],"running")

    def test_expiry_and_logout_remove_material(self):
        self.preview()
        self.now+=400
        self.assertEqual(self.model.view()["step"],"expired")
        self.assertRaises(PermissionError,self.next,"create")
        self.next("connect")
        self.preview()
        self.assertEqual(self.next("logout")["step"],"offline")
        self.assertNotIn("candidate",json.dumps(self.model.view()))

    def test_late_shared_files_never_enable_repeat_submit(self):
        self.preview()
        self.next("create")
        self.next("submit", confirmed=True)
        self.events["status"] = "awaiting"
        self.assertEqual(self.next("status")["step"], "awaiting")
        self.assertRaises(PermissionError, self.next, "submit", confirmed=True)
        self.events["status"] = "complete"
        self.assertEqual(self.next("status")["step"], "complete")
        self.assertEqual([op for op, _ in self.calls].count("submit"), 1)

    def test_changed_material_or_budget(self):
        for change in (dict(sha256=SHA), dict(size=0), dict(preset=True), dict(preset=2),
                       dict(mode="ecd"), dict(candidate="../new"), dict(atoms=-1), dict(extra=2)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.next("preview",spec={**SPEC,**change},data=MATERIAL)
        self.assertEqual(len(self.calls),1)

    def test_reviewed_policy(self):
        for change in (dict(ttl=0), dict(node_gib=12), dict(publication="unsafe"), dict(template="arbitrary"),
                       dict(modes=["quick","cancel"]), dict(options=[dict(cores=2,memory_gb=8,maxcore=4000)])):
            self.assertRaises(ValueError,registration,{**GRANT,**change})

    def test_disconnect_on_malformed_response(self):
        self.events["preview"]="accepted-by-untrusted-host"
        self.assertRaises(PermissionError,self.preview)
        self.assertEqual(self.model.view()["step"],"offline")

    def test_wrong_acknowledgement_and_missing_report_are_not_success(self):
        self.preview()
        self.next("create")
        self.model.call = lambda *a, **k: dict(stage="accepted", proof="c"*64, files=0, attachments=0)
        self.assertEqual(self.next("submit", confirmed=True)["step"], "unknown")
        for stage, files, attachments in (("complete", 0, 0), ("complete", 1, 3), ("awaiting", 4, 2)):
            self.model.call = lambda *a, **k: dict(stage=stage, proof="b"*64, files=files, attachments=attachments)
            self.assertEqual(self.next("status")["step"], "unknown")
