"""T39. Control-only project confirmation with real P04/P05 and inert tools."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import expect, sync_playwright

import local_project
import nmrflow
from studio_cases import case_zip
import test_freeze_local as freeze
from test_plan_budget import LIMITS, REQUEST
from test_portable_project import portable_payload
from test_studio_control import request, start
import web_studio as studio


def sample(raw=None, **edits):
    return dict(site="desk", request=dict(REQUEST, **edits),
                zip_base64=base64.b64encode(raw or case_zip("zero")).decode())


def approve(review, body):
    return dict(body, review_id=review["review_id"], plan_id=review["plan"]["plan_id"],
                confirm=True, accept_changes=True, accept_concurrency=True, accept_experiment=True)


class Fixture(freeze.LocalCase):
    def setUp(self):
        super().setUp()
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.now = 100
        self.server = start(self, local_control=True)
        self.control = self.server.control
        self.configure(self.control)
        self.token = self.control.issue("alice")

    def configure(self, control):
        from studio_projects import Projects, Site
        sites = {name: Site(lambda: self.site, LIMITS, REQUEST) for name in ("desk", "lab")}
        control.enable_projects("alice", Projects(self.state, sites, clock=lambda: self.now))

    def call(self, path, data=None, *, status=200, token=None, server=None, extra=(), origin=True):
        server = server or self.server
        headers = [("Host", server.url[7:]), ("Authorization", "Bearer " + (token or self.token))]
        body = b""
        method = "GET"
        if data is not None:
            method = "POST"
            body = data if isinstance(data, bytes) else json.dumps(data).encode()
            headers.extend([("Content-Type", "application/json"), ("Content-Length", str(len(body)))])
            if origin:
                headers.append(("Origin", server.url))
        code, raw = request(server, method, "/api/" + path, headers + list(extra), body)
        result = json.loads(raw)
        if status:
            self.assertEqual(code, status, (path, result.get("error")))
        self.assertNotIn(self.token, str(result))
        self.assertNotIn(str(self.root), str(result))
        return result if status else code

    def tearDown(self):
        subprocess.Popen.assert_not_called()
        nmrflow.run_candidate.assert_not_called()

    def projects(self):
        return list(self.root.glob("*/local-freeze.json"))


class ProjectGuard(Fixture):
    def test_every_write_rejects_before_probe_and_mutation(self):
        before = freeze.snapshot(self.root)
        for path, body in (("sites/save", dict(site="desk", request=REQUEST)), ("sites/clear", {}),
                           ("sites/probe", dict(site="desk", task="quick")),
                           ("projects/plan", sample()), ("projects/create", sample())):
            for headers in (dict(origin=False), dict(token="f"*64),
                            dict(extra=[("Content-Length", "1")]), dict(extra=[("Origin", "null")]),
                            dict(extra=[("Host", self.server.url[7:])]),
                            dict(extra=[("Content-Type", "application/json")])):
                self.call(path, body, **headers, status=403)
            self.call(path, body, token=self.control.issue("bob"), status=404)
        self.assertEqual(before, freeze.snapshot(self.root))
        self.probe.assert_not_called()

    def test_profiles_commands_and_smoke_cannot_come_from_the_client(self):
        before = freeze.snapshot(self.root)
        for body in (b'{"site":"desk","site":"lab","task":"quick"}', b'{"site":NaN}',
                     {"site": "desk", "task": "smoke"}, {"site": "desk", "task": "water"},
                     {"site": "desk", "task": "quick", "confirm_smoke": True}):
            self.call("sites/probe", body, status=400)
        for field in ("owner", "python", "env", "software", "limits", "edits", "directory", "command"):
            self.call("projects/plan", dict(sample(), **{field: "ignored?"}), status=400)
        self.call("sites/save", dict(site="lab", request=dict(REQUEST, cores=True)), status=400)
        self.call("projects/plan", dict(sample(), site="other"), status=404)
        self.assertEqual(before, freeze.snapshot(self.root))
        self.probe.assert_not_called()

    def test_saved_site_is_only_a_preference_and_clearing_is_durable(self):
        self.assertIsNone(self.call("sites")["preference"])
        pref = dict(site="lab", request=dict(REQUEST, concurrent=1))
        self.call("sites/save", pref)
        other = start(self, local_control=True)
        self.configure(other.control)
        session = dict(server=other, token=other.control.issue("alice"))
        self.assertEqual(self.call("sites", **session)["preference"], pref)
        self.call("sites/clear", {}, **session)
        self.assertIsNone(self.call("sites")["preference"])
        self.probe.assert_not_called()
        self.assertFalse(self.projects())

    def test_changed_input_target_and_probe_must_be_reviewed(self):
        body = sample()
        for changed, field in ((sample(case_zip("merged")), "input_sha256"),
                               (dict(body, site="lab"), "site"), (body, "site_fingerprint")):
            review = self.call("projects/plan", body)
            if field == "site_fingerprint":
                self.site["id"] = "another"
            reply = self.call("projects/create", approve(review, changed), status=409)
            self.assertTrue(any(d["field"].startswith(field) for d in reply["differences"]), field)
        self.assertFalse(self.projects())

    def test_unusable_preference_does_not_hide_sites_or_prevent_clearing(self):
        from studio_projects import Projects, Site
        self.call("sites/save", dict(site="desk", request=REQUEST))
        reduced = Site(lambda: self.site, dict(LIMITS, affinity_cores=3), dict(REQUEST, cores=2))
        other = start(self, local_control=True)
        other.control.enable_projects("alice", Projects(self.state, {"desk": reduced}))
        session = dict(server=other, token=other.control.issue("alice"))
        catalog = self.call("sites", **session)
        self.assertIsNone(catalog["preference"])
        self.assertTrue(catalog["preference_invalid"])
        self.assertEqual(catalog["sites"][0]["id"], "desk")
        self.call("sites/clear", {}, **session)
        self.assertIsNone(self.call("sites")["preference"])

    def test_invalid_new_budget_still_lists_each_changed_field(self):
        review = self.call("projects/plan", sample())
        reply = self.call("projects/create", approve(review, sample(cores=20, memory_bytes=50 << 30)), status=409)
        self.assertEqual({row["field"] for row in reply["differences"]},
                         {"request.cores", "request.memory_bytes"})
        self.assertFalse(self.projects())

    def test_late_expiry_drops_the_private_stage_before_rename(self):
        body = sample()
        review = self.call("projects/plan", body)
        validate = local_project._validate
        def expire(*args, **kwargs):
            self.now += 901
            return validate(*args, **kwargs)
        with patch.object(local_project, "_validate", side_effect=expire):
            self.call("projects/create", approve(review, body), status=409)
        self.assertFalse(self.projects() or list(self.root.glob(".freeze-*")))

    def test_cross_owner_records_are_not_discoverable_in_shared_state(self):
        self.configure_other()
        body = sample()
        review = self.call("projects/plan", body)
        record = self.call("projects/create", approve(review, body), status=201)
        self.call("sites/save", dict(site="desk", request=REQUEST))
        token = self.control.issue("other")
        self.assertIsNone(self.call("sites", token=token)["preference"])
        self.call("projects/" + record["project_id"], token=token, status=404)

    def configure_other(self):
        from studio_projects import Projects, Site
        self.control.enable_projects("other", Projects(self.state, {"desk": Site(lambda: self.site, LIMITS, REQUEST)}))

    def test_review_is_session_scoped_and_rechecks_after_probe(self):
        body = sample()
        confirm = approve(self.call("projects/plan", body), body)
        self.call("projects/create", confirm, token=self.control.issue("alice"), status=404)
        self.call("projects/create", confirm, token=self.control.issue("bob"), status=404)
        def revoke(*args, **kwargs):
            self.call("session/revoke", b"")
            return self.diagnose(*args, **kwargs)
        self.probe.side_effect = revoke
        self.call("projects/create", confirm, status=403)
        self.assertFalse(self.projects())

    def test_separate_confirmations_for_science_parallel_groups_and_peaks(self):
        raw = studio.api_export_zip(dict(portable_payload(), solvent="pyridine", sampling_solvation="alpb"))
        body = sample(raw["bytes"], concurrent=2)
        for flag in ("accept_changes", "accept_concurrency", "accept_experiment", "confirm"):
            review = self.call("projects/plan", body)
            self.assertIn("science", [row["kind"] for row in review["plan"]["changes"]])
            values = approve(review, body)
            self.call("projects/create", dict(values, **{flag: False}), status=409)
        self.assertFalse(self.projects())

    def test_same_review_cannot_publish_twice_and_new_host_can_reopen(self):
        body = sample()
        review = self.call("projects/plan", body)
        values = approve(review, body)
        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(lambda _: self.call("projects/create", values, status=None), range(2)))
        self.assertEqual(sorted(codes), [201, 409])
        path, = self.projects()
        key = "projects/" + path.parent.name
        self.call(key, token=self.control.issue("bob"), status=404)
        new = start(self, local_control=True)
        self.configure(new.control)
        record = self.call(key, server=new, token=new.control.issue("alice"))
        self.assertEqual(record["plan"], review["plan"])
        self.assertEqual(record["freeze_id"], local_project.check(path.parent, site=self.site)["freeze_id"])

    def test_optional_channel_receives_only_snapshot_data_and_never_retries_unknown(self):
        from studio_projects import Projects, Site
        from wsl_protocol import ChannelError
        channel = Mock()
        plan = local_project.preview(self.files, **self.facts)
        def preview(manifest, **kwargs):
            files = {p.relative_to(manifest.parent).as_posix(): p.read_text(encoding="utf8")
                     for p in manifest.parent.rglob("*") if p.is_file()}
            self.assertEqual(files, self.files)
            return {"plan": plan}
        channel.preview.side_effect = preview
        channel.create.side_effect = ChannelError("creation_unknown")
        server = start(self, local_control=True)
        server.control.enable_projects("alice", Projects(self.state, {"desk": Site(None, LIMITS, REQUEST,
                                                                                 channel=channel)}))
        session = dict(server=server, token=server.control.issue("alice"))
        body = sample(case_zip("merged"))
        values = approve(self.call("projects/plan", body, **session), body)
        reply = self.call("projects/create", values, status=409, **session)
        self.assertEqual(reply["error"], "creation_unknown")
        self.call("projects/create", values, status=409, **session)
        channel.create.assert_called_once()
        self.assertFalse(self.projects())


class ProjectBrowser(Fixture):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        super().setUp()
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 960})
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(5000)
        self.events, self.errors = [], []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("response", lambda r: self.events.append([r.request.method,
                                                             r.url.removeprefix(self.server.url), r.status]))
        self.open(self.token)
        self.page.select_option("#site", "desk")
        self.page.set_input_files("#bundle", dict(name="case.zip", mimeType="application/zip",
                                                  buffer=case_zip("zero")))

    def open(self, token):
        self.page.goto(self.server.url + "/wizard")
        self.page.evaluate("token => window.openProjectWizard(token)", token)

    def action(self, selector, path, status=200):
        with self.page.expect_response("**/api/" + path) as event:
            self.page.click("#" + selector)
        self.assertEqual(event.value.status, status)
        return event.value.json()

    def capture(self, name, data):
        self.assertFalse(self.errors)
        self.assertNotIn(self.token, self.page.content())
        self.assertEqual(self.page.evaluate("[localStorage.length,sessionStorage.length,document.cookie]"),
                         [0, 0, ""])
        if folder := os.getenv("STUDIO_WIZARD_EVIDENCE"):
            path = Path(folder)
            path.mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=path / (name + ".png"), full_page=True)
            output = dict(data=data, requests=self.events, browser=self.browser.version,
                          launches=subprocess.Popen.call_count, candidates=nmrflow.run_candidate.call_count)
            (path / (name + ".json")).write_text(json.dumps(output, indent=2), encoding="utf8")

    def test_probe_save_recheck_create_and_reopen(self):
        self.action("probe", "sites/probe")
        self.action("save", "sites/save")
        self.action("probe", "sites/probe")
        self.assertEqual(self.probe.call_count, 2)
        preview = self.action("plan", "projects/plan")
        expect(self.page.locator("#summary")).to_contain_text(preview["plan"]["plan_id"])
        self.assertFalse(self.projects())
        self.capture("preview", preview["plan"])
        self.page.check("#confirm")
        created = self.action("create", "projects/create", 201)
        key = created["project_id"]
        self.assertEqual(created["plan"], preview["plan"])
        self.assertEqual(len(self.projects()), 1)
        self.assertEqual(json.loads((self.root / key / "plan.json").read_bytes()), preview["plan"])
        self.action("clear", "sites/clear")
        self.open(self.control.issue("alice"))
        self.page.fill("#projectId", key)
        record = self.action("reopen", "projects/" + key)
        self.assertEqual(record, created)
        expect(self.page.locator("#summary")).to_contain_text(created["freeze_id"])
        self.capture("reopened", record)

    def test_desktop_host_only_delivers_sessions_to_its_own_wizard(self):
        import studio_setup
        profile = self.root / "profiles.json"
        profile.write_text(json.dumps({"offline": dict(limits=LIMITS, request=REQUEST)}), encoding="utf8")
        with patch("personal_site.load_site", return_value=self.site) as load:
            server = start(self, local_control=True)
            server.control.enable_projects("alice", studio_setup.profiles(self.state, profile))
            studio_setup.connect(self.page, server, "alice")
            self.page.select_option("#site", "offline")
            load.assert_not_called()
            self.action("probe", "sites/probe")
            load.assert_called_once_with("offline")
        self.assertFalse(self.projects())
        profile.write_text(json.dumps({"offline": dict(limits=LIMITS, request=REQUEST,
                                                       python="ignored?")}), encoding="utf8")
        with self.assertRaises(ValueError):
            studio_setup.profiles(self.state, profile)

    def test_budget_drift_and_expiry_are_visible_conflicts(self):
        self.action("plan", "projects/plan")
        self.page.fill("#cores", "3")
        self.page.fill("#memory", "10")
        self.page.check("#confirm")
        result = self.action("create", "projects/create", 409)
        for field in ("budget.v5.cores", "budget.v5.memory_gb"):
            expect(self.page.locator("#differences")).to_contain_text(field)
        self.capture("drift", result)
        self.action("plan", "projects/plan")
        self.now += 901
        self.page.check("#confirm")
        result = self.action("create", "projects/create", 409)
        expect(self.page.locator("#differences")).to_contain_text("expired")
        self.capture("expired", result)
        self.assertFalse(self.projects())

    def test_switch_site_and_confirm_science_parallelism_and_experiment_independently(self):
        page = self.page
        page.click("#langToggle")
        page.select_option("#site", "lab")
        page.fill("#concurrent", "2")
        raw = studio.api_export_zip(dict(portable_payload(), solvent="pyridine", sampling_solvation="alpb"))
        page.set_input_files("#bundle", dict(name="sample.zip", mimeType="application/zip", buffer=raw["bytes"]))
        review = self.action("plan", "projects/plan")
        expect(page.locator("#summary")).to_contain_text("sampling_solvation")
        for selector in ("#confirm", "#acceptExperiment", "#acceptConcurrency", "#acceptChanges"):
            expect(page.locator("#create")).to_be_disabled()
            page.check(selector)
        expect(page.locator("#create")).to_be_enabled()
        self.capture("approvals", review["plan"])
        record = self.action("create", "projects/create", 201)
        self.assertEqual((record["site"], record["peaks"]), ("lab", 7))
        self.assertEqual(len(self.projects()), 1)
