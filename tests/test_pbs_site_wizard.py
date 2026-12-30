"""PBS B26–B31. No user files, scheduler commands, installed tools or login sessions."""
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cluster_config
from pbs_access import Access, ENTRY, Registration
from pbs_environment import Package, discover, fingerprint, required
from resource_budget import GIB
from simlab import node_runner
from simlab.queue import open_queue
from simlab.site_wizard import (BOOTSTRAP, Channel, PIN, POLICIES, PrivateStore, SiteWizard, VERSIONS,
                                catalog, inventory)


def package(name, *, source="mirror"):
    data = ("simulated " + name).encode("ascii")
    candidate = next(t for t in catalog(inventory()) if t.canonical == name)
    tool = replace(candidate, source="personal", module="private-" + name,
                   digest=sha256(data).hexdigest(), location="private/" + name)
    return Package(tool, len(data), source), data


class AccessTests(unittest.TestCase):
    def test_b26_identity_account_mfa_key_change_and_login_failure(self):
        w = SiteWizard()
        for change in (dict(owner="other"), dict(site="other"), dict(mfa=False),
                       dict(agent_forwarded=True), dict(pins=(fingerprint("changed"),)),
                       dict(client=False), dict(expires=1), dict(scheduler="other"),
                       dict(grants=frozenset(("check", "shell")))):
            with self.subTest(change=change), self.assertRaises(PermissionError):
                w.connect(**change)
            self.assertFalse(w.channel.open)
            self.assertIsNone(w.access.view()["last_confirmed"])

    def test_b26_controlled_jump_requires_all_pins_and_does_not_forward_agent(self):
        w = SiteWizard()
        w.connect()
        pins = (fingerprint("jump"), PIN)
        registration = Registration(w.site, w.owner, pins, "test-register")
        access = Access(registration, w.project, lambda: 1)
        for changed in ((PIN,), (fingerprint("unknown"), PIN), pins[::-1]):
            with self.assertRaises(PermissionError):
                access.connect(Channel(replace(w.channel.peer, pins=changed)))
        self.assertEqual(access.connect(Channel(replace(w.channel.peer, pins=pins)))["state"], "connected")
        access.disconnect()

    def test_b26_no_credential_or_session_in_view_and_no_browser_command(self):
        w = SiteWizard()
        receipt = w.connect()
        self.assertEqual(set(receipt), {"site", "owner", "project", "source", "fingerprints",
                                         "last_confirmed", "version", "shared", "state",
                                         "capabilities", "queues", "software", "node_status"})
        self.assertNotIn("credential", json.dumps(receipt))
        with self.assertRaises(PermissionError):
            w.access.authorize(receipt)
        with self.assertRaises(PermissionError):
            w.authorize("shell", "request")

    def test_b26_expiry_network_sleep_reopen_and_switch_preserve_last_check(self):
        w = SiteWizard()
        w.connect()
        w.clock = 8
        request = w.authorize("status", "original")
        w.channel.close()
        with self.assertRaises(PermissionError):
            w.authorize("status", "original")
        self.assertEqual(w.access.view()["last_confirmed"], 8)
        w.connect()
        w.clock += 600
        with self.assertRaises(PermissionError):
            w.authorize("status", "original")
        self.assertFalse(w.channel.open)
        self.assertEqual(w.access.view()["state"], "expired")
        w.connect()
        w.access.disconnect("sleep")
        self.assertFalse(w.channel.open)
        with self.assertRaises(PermissionError):
            w.connect(owner="second")
        w.connect()
        self.assertEqual(w.authorize("status", "original")["request"], request["request"])
        w.logout()
        with self.assertRaises(PermissionError):
            w.authorize("cancel", "original")
        with self.assertRaises(PermissionError):
            SiteWizard().authorize("status", "original")

    def test_b27_bootstrap_requires_reviewed_artifact_confirmation_and_private_grant(self):
        w = SiteWizard()
        w.connect(versions=("entry-v0",))
        op = w.operation("prepare", "install-1")
        with self.assertRaises(PermissionError):
            w.authorize("submit", "job-1")
        result = w.access.bootstrap(op, BOOTSTRAP)
        self.assertEqual(result["bytes"], len(BOOTSTRAP))
        self.assertFalse(result["installed"])
        with self.assertRaises(ValueError):
            w.access.bootstrap(op, b"unreviewed", confirmed=True)
        self.assertFalse(w.channel.entries)
        self.assertTrue(w.access.bootstrap(op, BOOTSTRAP, confirmed=True)["installed"])
        self.assertEqual(w.channel.peer.versions, ("entry-v0", ENTRY))
        self.assertFalse(w.channel.open)
        w.connect(versions=w.channel.peer.versions)
        self.assertTrue(w.access.bootstrap(op, BOOTSTRAP, confirmed=True)["reuse"])
        w.connect(versions=(), storage=replace(w.storage, private=False))
        with self.assertRaises(PermissionError):
            w.access.bootstrap(op, BOOTSTRAP, confirmed=True)
        self.assertFalse(w.channel.entries)
        w.connect(grants=frozenset(("check",)))
        with self.assertRaises(PermissionError):
            w.access.bootstrap(op, BOOTSTRAP, confirmed=True)

    def test_b27_request_bound_to_site_actor_project_entry_action_id_and_expiry(self):
        w = SiteWizard()
        w.connect()
        op = w.operation("status", "request")
        for change in (dict(site="other"), dict(owner="other"), dict(project="other"),
                       dict(version="previous"), dict(action="qsub -q x"), dict(expires=w.clock),
                       dict(expires=999), dict(request="../run.sh"), dict(request="a\n-b")):
            with self.subTest(change=change), self.assertRaises((PermissionError, ValueError)):
                w.access.authorize(replace(op, **change))
        w.channel.peer = replace(w.channel.peer, owner="other")
        with self.assertRaises(PermissionError):
            w.access.authorize(op)
        self.assertFalse(w.channel.open)

    def test_b27_unknown_storage_keeps_probe_but_blocks_create_submit_and_publish(self):
        w = SiteWizard()
        for key in vars(w.storage):
            w.connect(storage=replace(w.storage, **{key: None}))
            w.preview()
            for action in ("create", "submit", "publish"):
                with self.subTest(key=key, action=action), self.assertRaises(PermissionError):
                    w.authorize(action, "request")
            self.assertTrue(w.authorize("check", "probe"))


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.w = SiteWizard()
        self.w.connect()
        self.scope = ["lab.invalid", "pbs-user", "pub_cpu", "x86_64", "v5", "sample"]
        self.tools = catalog(inventory())

    def choose(self, tools, **kwargs):
        return discover("refine", tools, versions=VERSIONS, scope=self.scope, checked=1, **kwargs)

    def test_b28_task_resources_and_hidden_unknown_or_unlicensed_modules(self):
        self.assertNotIn("orca", required("quick"))
        self.assertNotIn("crest", required("fixed"))
        self.assertNotIn("obabel-formats", required("fixed"))
        self.assertTrue({"orca", "openmpi", "calibration", "shermo", "isostat", "openpyxl",
                         "xtb-data", "obabel-formats"} <= set(required("refine")))
        self.assertIn("matplotlib", required("ecd"))
        items = [replace(t, approved=False) if t.name == "crest" else t for t in self.tools]
        result = self.choose(items, hidden=("crest",))
        self.assertEqual(result["unavailable"], {"crest": "hidden"})
        self.assertNotIn("crest", {t["name"] for t in result["menu"]})
        self.w.tools["orca"]["licensed"] = False
        self.assertIn("orca", self.w.preview("refine")["missing"])
        self.assertFalse(self.w.preview("quick")["missing"])

    def test_b28_hierarchy_abi_order_conflicting_python_and_manual_choice(self):
        mpi = next(t for t in self.tools if t.name == "mpi")
        wrong = replace(mpi, module="a-mpi", abi="other")
        result = self.choose([wrong] + self.tools)
        self.assertFalse(result["missing"])
        self.assertEqual(next(t["reason"] for t in result["menu"] if t["module"] == wrong.module),
                         "mpi-build")
        order = result["order"]
        self.assertLess(order.index("compiler-1"), order.index("mpi-4"))
        self.assertLess(order.index("mpi-4"), order.index("orca-7"))
        self.assertIn("orca", self.choose([wrong] + self.tools, choose={"openmpi": "a-mpi"})["missing"])
        with self.assertRaises(ValueError):
            self.choose(self.tools + [mpi])
        python = next(t for t in self.tools if t.name == "python")
        broken = replace(python, module="a-python", loadable=False)
        self.assertNotIn("a-python", self.choose(self.tools + [broken])["order"])
        self.assertIn("openmpi", self.choose([t for t in self.tools if t.name != "compiler"])["missing"])

    def test_b28_verified_precedence_account_and_module_expiration(self):
        tool = next(t for t in self.tools if t.name == "crest")
        personal = replace(tool, module="already-installed", source="personal")
        record = replace(tool, module="record", source="verified")
        offered = [record, personal, *self.tools]
        evidence = [fingerprint([self.scope, asdict(record)])]
        selected = self.choose(offered, previous=evidence)
        self.assertIn("record", selected["order"])
        self.assertNotIn("record", self.choose(offered)["order"])
        self.assertIn("already-installed", self.choose(offered, choose={"crest": personal.module})["order"])
        self.scope = [*self.scope[:1], "other", *self.scope[2:]]
        self.assertNotIn("record", self.choose(offered, previous=evidence)["order"])
        original = self.w.preview()
        self.w.tools["orca"]["version"] -= 1
        self.assertEqual(self.w.preview()["environment"], original["environment"])
        self.w.tools["crest"]["version"] -= 1
        with self.assertRaises(PermissionError):
            self.w.authorize("submit", "r")
        self.assertNotEqual(self.w.preview()["environment"], original["environment"])

    def test_b29_reuse_and_private_mirror_repairs_only_missing_dependency(self):
        w = self.w
        store = w.private_store = PrivateStore()
        self.addCleanup(store.temp.cleanup)
        self.assertEqual(w.prepare("refine")["changes"], [])
        w.tools = w.compute = inventory("missing-dependency")
        pkg, data = package("crest")
        kwargs = dict(packages={"crest": pkg}, payloads={"crest": data})
        plan = w.prepare("quick", **kwargs)
        self.assertEqual([c["name"] for c in plan["changes"]], ["crest"])
        self.assertEqual(plan["changes"][0]["direction"], "site-local")
        self.assertEqual(plan["peak_bytes"], len(data) * 2)
        self.assertFalse(w.versions)
        w.versions["old"] = {"crest": b"old"}
        for key, value in (("writable", False), ("allowed_node", False), ("available", 1)):
            saved = getattr(w, key)
            setattr(w, key, value)
            with self.subTest(key=key), self.assertRaises(PermissionError):
                w.prepare("quick", **kwargs, confirmation=fingerprint(plan))
            setattr(w, key, saved)
        with self.assertRaises(PermissionError):
            w.prepare("quick", **kwargs, mirror=False, confirmation=fingerprint(plan))
        with self.assertRaises(ValueError):
            w.prepare("quick", packages={"crest": pkg}, payloads={"crest": data[::-1]},
                      confirmation=fingerprint(plan))
        self.assertEqual(set(w.versions), {"old"})
        w.prepare("quick", **kwargs, confirmation=fingerprint(plan))
        self.assertEqual(w.versions["old"], {"crest": b"old"})
        self.assertEqual(w.versions[plan["destination"]], {"crest": data})
        self.assertEqual((store.root / plan["destination"] / "crest").read_bytes(), data)
        self.assertEqual(len(list(store.folder.iterdir())), 1)
        self.assertFalse(w.preview()["missing"])
        self.assertFalse(w.prepare("quick", **kwargs)["changes"])

    def test_b29_restricted_package_requires_explicit_transfer_license_and_matching_mpi(self):
        w = self.w
        w.tools = w.compute = inventory("missing-orca")
        pkg, data = package("orca", source="restricted")
        self.assertFalse(w.preview()["missing"])
        self.assertIn("orca", w.preview("refine")["missing"])
        for key in (dict(transfer=True), dict(license_confirmed=True), {}):
            blocked = w.prepare("refine", packages={"orca": pkg}, **key)
            self.assertIn("orca", blocked["blocked"])
            self.assertFalse(blocked["changes"])
        mismatch = replace(pkg, tool=replace(pkg.tool, abi="other"))
        self.assertIn("orca", w.prepare("refine", packages={"orca": mismatch}, transfer=True,
                                        license_confirmed=True)["blocked"])
        kwargs = dict(packages={"orca": pkg}, payloads={"orca": data}, transfer=True,
                      license_confirmed=True)
        allowed = w.prepare("refine", **kwargs)
        self.assertFalse(w.versions)
        self.assertEqual(allowed["changes"][0]["direction"], "to-site")
        w.connect(grants=frozenset({"check", "prepare"}))
        with self.assertRaises(PermissionError):
            w.prepare("refine", **kwargs, confirmation=fingerprint(allowed))
        self.assertFalse(w.versions)
        w.connect()
        w.prepare("refine", **kwargs, confirmation=fingerprint(allowed))
        self.assertFalse(w.preview("refine")["missing"])
        self.assertFalse(w.prepare("refine", **kwargs)["changes"])


class ResourceTests(unittest.TestCase):
    def test_b30_verified_vs_visible_limits_and_pricing(self):
        w = SiteWizard()
        self.assertEqual(w.connect()["queues"]["sim-view"], "visible")
        w.policy = replace(w.policy, verified=False)
        self.assertEqual(w.policy.state, "permitted")
        with self.assertRaises(PermissionError):
            w.preview()
        w.policy = POLICIES[w.queue]
        result = w.preview()
        self.assertEqual((result["core_hours"], result["concurrent"], result["cost"]), (12, 2, None))
        w.policy = replace(w.policy, rate_per_core_hour=2)
        self.assertEqual(w.preview()["cost"], 24)
        for change in (dict(memory_gb=28), dict(batches=13), dict(walltime="72:00:01"),
                       dict(walltime="00:00:00"), dict(walltime="01:00:00\n-q x"), dict(cores=True),
                       dict(cores=9), dict(maxcore=2700), dict(memory_gb=12.5)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                w.preview(**change)
            with self.assertRaises(PermissionError):
                w.authorize("create", "project")

    def test_b30_legacy_scheduler_agrees_and_structured_template_is_separate(self):
        w = SiteWizard()
        w.connect()
        site = dict(scheduler=dict(type="pbs", queue="pub_cpu", walltime="13:42:01",
                                  node_resource="nodes=1:ppn={cores}", extra_qsub_args=[]))
        plan = w.preview(walltime="13:42:01")
        self.assertEqual(plan["argv"], cluster_config.scheduler_arguments(site, plan))
        self.assertNotIn("mem=", " ".join(plan["argv"]))
        for change in (dict(queue="x\n-q y"), dict(account="-q"), dict(template="select-mpi"),
                       dict(scheduler="slurm"), dict(template="nodes=2:ppn=1")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(w.policy, **change)
        w = SiteWizard(queue="sim-cpu")
        w.connect()
        other = w.preview()
        self.assertEqual(other["argv"].count("-q"), 1)
        self.assertIn("select=1:ncpus=4:mpiprocs=4:mem=32gb", other["argv"])
        self.assertEqual(other["argv"][-2:], ["-A", "test-budget"])
        with open_queue() as q:
            self.assertFalse(q.events())
            job = q.qsub(["A"], queue=other["queue"])
            self.assertEqual(job.returncode, 0)
            self.assertEqual(q.accepted()[0]["queue"], other["queue"])

    def test_b31_s04_allocations_and_login_compute_drift(self):
        with open_queue() as q:
            w = SiteWizard(queue="sim-cpu")
            w.connect()
            w.preview("refine")
            self.assertFalse(q.events())
            job_id = q.qsub(["A"], queue=w.queue).stdout.strip()
            q.advance(1)
            self.assertIn("job_state = R", q.qstat(job_id).stdout)
            for fault in ("ok", "slots", "split", "nodefile", "memory", "shared", "noexec",
                          "mpi", "login-only", "version", "license"):
                with self.subTest(fault=fault), TemporaryDirectory() as root:
                    inputs = node_runner.allocation(Path(root), fault)
                    w.tools, w.compute = inputs["login"], inputs["compute"]
                    w.preview("refine")
                    inputs = dict(nodes=inputs["nodes"], shared=inputs["shared"],
                                  executable=inputs["scratch"] == "exec",
                                  limits=dict(affinity_cores=4, available_bytes=inputs["memory_kib"] * 1024))
                    if fault == "ok":
                        self.assertEqual(w.node(job_id, **inputs)["node_status"], "verified")
                    else:
                        with self.assertRaises((ValueError, PermissionError)):
                            w.node(job_id, **inputs)
            self.assertEqual([event["command"] for event in q.events()], ["qsub", "clock", "qstat"])

    def test_b31_verify_every_allocation_and_reject_changed_limits_without_chemistry(self):
        w = SiteWizard()
        w.connect()
        self.assertEqual(w.preview()["node_status"], "pending")
        first = w.node("1.pbs.test")
        for change in (dict(approved=False), dict(queue="other"), dict(nodes=["n"] * 3),
                       dict(nodes=["n", "n", "m", "m"]), dict(cpu_compatible=False),
                       dict(scratch_free=1), dict(work_free=1),
                       dict(limits=dict(affinity_cores=8, quota_millicores=3999, available_bytes=32 * GIB)),
                       dict(limits=dict(affinity_cores=8, available_bytes=32 * GIB,
                                        cgroup_remaining_bytes=16 * GIB))):
            with self.subTest(change=change), self.assertRaises((ValueError, PermissionError)):
                w.node("2.pbs.test", **change)
        with self.assertRaises(PermissionError):
            w.node("2")
        with self.assertRaises(PermissionError):
            w.node("2.-")
        self.assertEqual(first["verification"], w.node("2.pbs.test")["verification"])
        w.queue = "sim-cpu"
        with self.assertRaises(PermissionError):
            w.authorize("submit", "original")
        with self.assertRaises((ValueError, PermissionError)):
            w.node("3.pbs.test")

    def test_b31_recheck_grant_policy_and_login_environment_at_job_start(self):
        w = SiteWizard()
        w.connect(grants=frozenset({"check"}))
        w.preview()
        with self.assertRaises(PermissionError):
            w.node("1.pbs.test")
        w.connect()
        w.preview("refine")
        w.policy = replace(w.policy, remaining_jobs=11)
        with self.assertRaises(PermissionError):
            w.node("1.pbs.test")
        w.preview("refine")
        w.tools["mpi"]["version"] -= 1
        with self.assertRaises(PermissionError):
            w.node("2.pbs.test")
