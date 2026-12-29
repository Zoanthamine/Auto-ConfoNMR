"""A04. Project and environment contracts without a desktop, external tools or real sites."""
import ast
import base64
from copy import deepcopy
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import local_project
import nmrflow
import personal_site
import site_service
from site_doctor import diagnose
from site_observer import observe
from site_probes import fingerprint
from site_simulation import PROFILES
from studio_cases import case_zip
from studio_projects import Projects, Site
from test_freeze_local import LocalCase, snapshot
from test_plan_budget import LIMITS, REQUEST
from test_wsl_entry import COST, TARGET
import wsl_channel
import wsl_entry
import wsl_protocol as wire


class SimulatedModules:
    """Synthetic B25 declarations. Never reports queue eligibility or an execution credential."""
    backend = "pbs-simulation"

    def __init__(self, card):
        self.card = card

    def discover(self, task):
        needed = ["python", "crest"] + (["orca"] if task == "refine" else [])
        items = {k: "ok" if k in self.card.software else "missing" for k in needed}
        items["shared"] = "ok" if self.card.shared is True else "no_shared_directory"
        sources = dict.fromkeys(items, "read_only_module")
        sources["shared"] = "site_policy"
        if self.card.install == "preinstalled" and "missing" in items.values():
            items["installation"] = "forbidden"
            sources["installation"] = "site_policy"
        return dict(task=task, items=items, sources=sources, status="unverified",
                    fingerprint=fingerprint([task, asdict(self.card)]))


class ServiceTests(LocalCase):
    def setUp(self):
        super().setUp()
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.native = Site(lambda: self.site, LIMITS, REQUEST)
        self.customer = Projects(self.state, {"desk": self.native})
        self.body = dict(site="desk", request=REQUEST, zip_base64=base64.b64encode(case_zip("merged")).decode())

    def tearDown(self):
        subprocess.Popen.assert_not_called()
        nmrflow.run_candidate.assert_not_called()

    def request(self, action, body=None, code=200):
        raw = json.dumps(body).encode() if body is not None else None
        actual, result = self.customer.handle("/api/" + action, raw, "owner", "session", lambda: None)
        self.assertEqual(actual, code, result.get("error"))
        self.assertNotIn(str(self.root), str(result))
        return result

    def consent(self):
        view = self.request("projects/plan", self.body)
        return dict(self.body, review_id=view["review_id"], plan_id=view["plan"]["plan_id"],
                    confirm=True, accept_changes=True, accept_experiment=True, accept_concurrency=True)

    def test_no_transport_or_adapter_dispatch_in_project_service(self):
        tree = ast.parse(Path(site_service.__file__).read_bytes())
        imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        imported.update(node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom))
        self.assertFalse(imported & {"personal_site", "site_doctor", "site_probes", "site_adapters",
                                     "wsl_channel", "wsl_protocol", "local_project", "subprocess"})
        self.assertFalse(any(isinstance(n, ast.Attribute) and n.attr == "channel" for n in ast.walk(tree)))

    def test_read_only_diagnostics_do_not_save_or_run_smoke_checks(self):
        self.probe.side_effect = diagnose
        del self.site["software"]["crest"]
        before = snapshot(self.root)
        with (patch("site_probes.python_info", return_value={}),
              patch("site_probes.package_info", return_value={}),
              patch("personal_site.save_site", side_effect=AssertionError("mutation")),
              patch.dict(sys.modules, {"orca_smoke": None, "wsl_channel": None})):
            result = self.request("sites/probe", dict(site="desk", task="quick"))
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["reasons"], {"crest": "missing"})
            self.assertEqual(result["sources"]["crest"], "profile")
            self.assertEqual(result["sources"]["numpy"], "runtime")
            self.assertNotIn("orca", result["items"])
            self.assertFalse(result["can_execute"] or result["can_install"])
            self.request("sites/probe", dict(site="desk", task="water"), 400)
            self.request("sites/probe", dict(site="desk", task="refine-xyz"), 400)
            self.request("sites/probe", dict(site="desk", task="quick", command="help"), 400)
            self.request("sites/repair", dict(site="desk", task="quick"), 400)
            self.assertEqual(self.probe.call_count, 1)
        self.assertEqual(snapshot(self.root), before)

    def test_scope_drift_and_incomplete_model_cannot_reuse_ready_status(self):
        limits = dict(LIMITS)
        site = Site(lambda: self.site, limits, REQUEST)
        self.probe.side_effect = None
        self.probe.return_value = dict(status="ready", fingerprint="a"*64,
                                       items={"python": dict(status="ok")})
        current = site.probe("model")
        self.assertEqual(current["status"], "unverified")
        limits["affinity_cores"] = 6
        self.assertTrue(site.recheck(current)["invalidated"])
        root = self.root / "jobs"
        root.mkdir()
        self.site["work_root"] = str(root)
        current = site.probe("quick")
        self.assertFalse(site.recheck(current)["invalidated"])
        root.rename(self.root / "old-jobs")
        root.mkdir()
        self.assertTrue(site.recheck(current)["invalidated"])

    def test_host_only_repair_confirm_then_recheck_and_reject_drift(self):
        self.enterContext(patch.dict(os.environ, dict(APPDATA=str(self.root), XDG_CONFIG_HOME=str(self.root))))
        tools = deepcopy(self.site["software"])
        del self.site["software"]["crest"]
        saved = personal_site.save_site(self.site, confirmed=True)
        site = Site(lambda: personal_site.load_site("offline"), LIMITS, REQUEST, repair=tools)
        before = snapshot(self.root)
        review = site.preview_repair("quick")
        self.assertEqual(review["change"]["changed"], ["crest"])
        for approval in (False, 1, None):
            with self.assertRaises(PermissionError):
                site.apply_repair(review, confirmed=approval)
        with self.assertRaisesRegex(ValueError, "Stale"):
            site.apply_repair(dict(review, change={"command": "install"}), confirmed=True)
        self.assertEqual(snapshot(self.root), before)
        self.site["cpu_flag"] = "avx"
        personal_site.save_site(self.site, confirmed=True)
        with self.assertRaisesRegex(ValueError, "Stale"):
            site.apply_repair(review, confirmed=True)
        self.assertTrue(site.recheck(review["before"])["invalidated"])
        revised = site.preview_repair("quick")
        result = site.apply_repair(revised, confirmed=True)
        self.assertTrue(result["invalidated"])
        self.assertFalse(site.recheck(result["current"])["invalidated"])
        self.assertEqual(json.loads(saved.read_bytes()), dict(self.site, software=tools))
        self.assertEqual(json.loads(saved.with_suffix(".json.bak").read_bytes()), self.site)
        with self.assertRaisesRegex(ValueError, "No profile change"):
            site.apply_repair(revised, confirmed=True)

    def test_replaced_registration_and_late_site_change_never_publish(self):
        body = self.consent()
        self.customer.sites["desk"] = Site(lambda: self.site, LIMITS, REQUEST)
        rejected = self.request("projects/create", body, 409)
        self.assertEqual(rejected["error"], "registration_changed")
        body = self.consent()
        validate = local_project._validate

        def replace_site(*args, **kw):
            hashes = validate(*args, **kw)
            self.site["id"] = "changed"
            return hashes

        with patch.object(local_project, "_validate", side_effect=replace_site):
            self.request("projects/create", body, 409)
        self.assertFalse(list(self.root.glob("*/local-freeze.json")))
        self.assertFalse(list(self.root.glob(".freeze-*")))
        self.assertFalse(list(self.state.iterdir()))

    def test_native_budget_change_then_one_shot_freeze_and_owner_receipt(self):
        with patch.dict(sys.modules, {"wsl_channel": None, "wsl_entry": None, "wsl_protocol": None}):
            before = snapshot(self.root)
            consent = self.consent()
            revised = dict(consent, request=dict(REQUEST, cores=3))
            self.request("projects/create", revised, 409)
            self.assertEqual(snapshot(self.root), before)
            created = self.request("projects/create", consent, 201)
            self.assertEqual(self.request("projects/create", consent, 409)["error"], "already_used")
            after = snapshot(self.root)
            self.customer = Projects(self.state, {})
            self.assertEqual(self.request("projects/" + created["project_id"]), created)
            self.assertEqual(snapshot(self.root), after)
            self.assertEqual(len(list(self.root.glob("*/local-freeze.json"))), 1)
            self.assertFalse(any(p.endswith((".db", ".sqlite", ".pbs")) for p in after))

    def receiver(self):
        self.channel = wsl_channel.Channel(TARGET, self.root, COST)
        self.identity = self.enterContext(patch.object(wsl_entry, "_identity"))
        self.enterContext(patch("personal_site.load_site", side_effect=lambda _: deepcopy(self.site)))
        self.enterContext(patch.object(wsl_entry, "_storage", return_value=dict(
            roles={"work": "dev", "scratch": "dev"},
            volumes={"dev": {"required_bytes": 500, "free_bytes": 600}})))
        self.enterContext(patch.object(wsl_entry, "_capacity", return_value=LIMITS))
        self.enterContext(patch.object(self.channel, "_connect", return_value=([], "/work", {})))
        self.enterContext(patch.object(wsl_channel, "_mount", return_value="unavailable"))
        self.enterContext(patch.object(wsl_channel, "_run", side_effect=self.receive))
        self.requests = []
        self.site_info = Site(None, LIMITS, REQUEST, channel=self.channel)
        self.customer = Projects(self.state, {"desk": self.site_info})

    def receive(self, args, *, data, timeout):
        msg = wire.decode(data)
        self.requests.append(msg)
        reply = wire.decode(wsl_entry.respond(data))
        if "receipt" in reply.get("result", {}):
            # Receiver and client use a synthetic POSIX work root on both platforms.
            receipt = reply["result"]["receipt"]
            receipt["root"] = "/work/" + msg["body"]["project"]
            del receipt["freeze_id"]
            receipt["freeze_id"] = fingerprint(receipt)
        return subprocess.CompletedProcess(args, 0, wire.encode(reply), b"")

    def test_wsl_discovery_is_purpose_bound_and_rejects_extra_fields(self):
        self.receiver()
        before = snapshot(self.root)
        self.probe.side_effect = None
        self.probe.return_value = dict(status="blocked", fingerprint="a"*64,
                                       items={"orca": dict(status="missing", detail="private path")})
        facts = self.request("sites/probe", dict(site="desk", task="refine"))
        self.assertEqual(facts["backend"], "wsl")
        self.assertEqual(facts["reasons"], {"orca": "missing"})
        self.assertNotIn("private path", str(facts))
        msg, = self.requests
        self.assertEqual((msg["action"], msg["body"]), ("discover", dict(task="refine", storage=COST)))
        for bad in (dict(command="help"), dict(site="other"), dict(task="water"), dict(task="other")):
            request = dict(msg, body=dict(msg["body"], **bad))
            response = wire.decode(wsl_entry.respond(wire.encode(request)))
            self.assertEqual(response["error"], "invalid_request")
        self.assertEqual(self.identity.call_count, 1)
        self.assertEqual(snapshot(self.root), before)
        reply = wire.decode(wsl_entry.respond(wire.encode(msg)))["result"]
        for invalid in (dict(task="quick"), dict(status="ready"), dict(path="private path"),
                        dict(items={"other": "ok"}), dict(sources={}), dict(fingerprint="x")):
            bad = dict(reply, observation=dict(reply["observation"], **invalid))
            with self.assertRaisesRegex(wire.ChannelError, "invalid_response"):
                wire.check_result(msg, bad, "/work")

    def test_wsl_wrong_target_and_revoked_identity_do_not_send_inputs(self):
        self.receiver()
        self.identity.side_effect = wire.ChannelError("wrong_user")
        self.request("sites/probe", dict(site="desk", task="quick"), 400)
        self.probe.assert_not_called()
        self.identity.side_effect = None
        consent = self.consent()
        self.channel.target = replace(TARGET, user="another")
        self.request("projects/create", consent, 409)
        self.assertEqual([m["action"] for m in self.requests], ["discover", "preview"])
        self.assertFalse(list(self.root.glob("*/local-freeze.json")))

    def test_wsl_revalidates_profile_before_commit(self):
        self.receiver()
        consent = self.consent()
        validate = local_project._validate

        def replace_site(*args, **kw):
            hashes = validate(*args, **kw)
            self.site["cpu_flag"] = "avx"
            return hashes

        with patch.object(local_project, "_validate", side_effect=replace_site):
            self.request("projects/create", consent, 409)
        self.assertFalse(list(self.root.glob("*/local-freeze.json")))
        self.assertFalse(list(self.root.glob(".freeze-*")))

    def test_wsl_preview_create_and_reread_send_no_job_messages(self):
        self.receiver()
        consent = self.consent()
        record = self.request("projects/create", consent, 201)
        self.assertEqual(self.request("projects/" + record["project_id"]), record)
        self.assertEqual([m["action"] for m in self.requests], ["preview", "preview", "create"])
        final = self.requests[-1]["body"]
        self.assertEqual(final["project"], record["project_id"])
        self.assertEqual(final["plan_id"], consent["plan_id"])
        self.assertEqual(final["data"]["files"], self.files)
        self.assertEqual(final["request"], REQUEST)
        self.assertTrue((self.root / final["project"] / "local-freeze.json").is_file())

    def test_simulated_pbs_replaces_only_host_factory_without_writers(self):
        target = SimulatedModules(PROFILES[0].card)
        site = site_service.RegisteredSite(LIMITS, REQUEST, {}, discovery=target)
        self.customer = Projects(self.state, {"desk": site})
        catalog, = self.request("sites")["sites"]
        self.assertFalse(catalog["can_create"] or catalog["can_repair"])
        before = snapshot(self.root)
        initial = site.probe("quick")
        self.assertEqual(initial["status"], "unverified")
        for card, reason in (
            (PROFILES[1].card, {"crest": "missing"}),
            (PROFILES[2].card, {"orca": "missing"}),
            (PROFILES[3].card, {"crest": "missing", "installation": "forbidden"}),
            (replace(PROFILES[0].card, shared=False), {"shared": "no_shared_directory"}),
        ):
            with self.subTest(reason=reason):
                target.card = card
                view = self.request("sites/probe", dict(site="desk", task="refine"))
                self.assertEqual(view["backend"], "pbs-simulation")
                self.assertEqual(view["status"], "blocked")
                self.assertEqual(view["reasons"], reason)
                self.assertNotIn("queue", str(view))
                self.assertFalse(view["can_install"] or view["can_execute"])
                self.assertTrue(site.recheck(initial)["invalidated"])
                with observe() as monitor:
                    site.probe("quick")
                    with self.assertRaises(PermissionError):
                        site.preview_repair("quick")
                    with self.assertRaises(PermissionError):
                        site.apply_repair({}, confirmed=True)
                self.assertEqual(monitor.report()["status"], "observed")
                self.assertFalse(any(monitor.real.values()) or any(monitor.simulation.values()))
                self.assertEqual(self.request("projects/plan", self.body, 409)["error"], "read_only_site")
        self.probe.assert_not_called()
        self.assertEqual(snapshot(self.root), before)
