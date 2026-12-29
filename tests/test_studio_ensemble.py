"""T43. Use the trusted Studio host and Chromium, with no chemistry tools."""
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from ensemble_cases import bundle
import local_project
import nmrflow
from portable_archive import read_directory, read_zip
import studio_projects
import studio_setup
from test_portable_import import zipped
from test_studio_control import start
import test_studio_projects as projects
from test_studio_tasks import Engine


class EnsembleCase(projects.Fixture):
    def configure(self, control):
        self.raw, self.ensemble = bundle()
        self.path = self.root / "private-source.json"
        self.path.write_bytes(self.ensemble["text"].encode())
        self.registered = {"full": dict(path=str(self.path), sha256=self.ensemble["sha256"])}
        self.body = dict(projects.sample(self.raw), ensemble="full")
        self.engine = Engine()
        self.install(control, self.registered)

    def install(self, control, registered):
        def site(sources):
            return studio_projects.Site(lambda: self.site, projects.LIMITS, projects.REQUEST,
                                        ensembles=sources)
        sites = {"desk": site(registered), "lab": site({})}
        control.enable_projects("alice", studio_projects.Projects(self.state, sites))
        control.enable_runs("alice", {"desk": lambda record: self.engine}, submit=True)

    def closed(self):
        other = start(self, local_control=True)
        self.install(other.control, {})
        return dict(server=other, token=other.control.issue("alice"))


class EnsembleGuard(EnsembleCase):
    def test_catalogue_exposes_only_local_aliases_and_accepts_no_inline_sources(self):
        profile = self.root / "catalogue.json"
        def load(aliases):
            row = dict(limits=projects.LIMITS, request=projects.REQUEST, ensembles=aliases)
            profile.write_text(json.dumps({"desk": row}), encoding="utf8")
            return studio_setup.profiles(self.state, profile)
        self.assertEqual(load(self.registered).sites["desk"].ensembles, self.registered)
        entry = self.registered["full"]
        for aliases in (None, {"../escape": entry}, {"x": dict(entry, sha256=True)},
                        {"x": dict(entry, path="relative")}, {"x": dict(entry, command="bad")}):
            with self.subTest(aliases=aliases), self.assertRaises(ValueError):
                load(aliases)
        sites = self.call("sites")["sites"]
        self.assertEqual([s["ensembles"] for s in sites], [["full"], []])
        self.assertNotIn(self.ensemble["sha256"], str(sites))
        self.call("projects/plan", dict(self.body, site="lab"), status=404)
        self.call("projects/plan", self.body, status=404, **self.closed())
        for changed in (dict(ensemble=self.ensemble), dict(ensemble=str(self.path)),
                        dict(ensemble=None), dict(sha256=entry["sha256"]), dict(ensemble=True)):
            self.call("projects/plan", dict(self.body, **changed), status=400)
        self.probe.assert_not_called()

    def test_no_implicit_downgrade_and_no_creation_after_source_drift(self):
        review = self.call("projects/plan", self.body)
        approval = projects.approve(review, self.body)
        self.call("projects/create", dict(approval, accept_changes=False), status=409)
        self.call("projects/create", projects.approve(review, projects.sample(self.raw)), status=409)
        self.path.write_bytes(self.path.read_bytes() + b" ")
        self.call("projects/create", approval, status=409)
        self.call("projects/plan", self.body, status=400)
        self.assertFalse(self.projects())
        self.assertFalse(self.engine.calls)

    def test_adding_a_bom_to_the_companion_sdf_changes_its_identity(self):
        files = read_zip(self.raw)
        files["inputs/B.sdf"] = "\ufeff" + files["inputs/B.sdf"]
        changed = dict(self.body, **zipped(files))
        self.call("projects/plan", changed, status=400)
        self.probe.assert_not_called()
        review = self.call("projects/plan", self.body)
        self.call("projects/create", projects.approve(review, changed), status=409)
        self.assertFalse(self.projects())
        # Ordinary Studio v1 imports continue to accept a UTF-8 BOM.
        del changed["ensemble"]
        self.assertEqual(self.call("projects/plan", changed)["plan"]["source"]["kind"], "new_sampling")

    def test_source_replaced_during_local_freeze_discards_the_stage(self):
        review = self.call("projects/plan", self.body)
        approval = projects.approve(review, self.body)
        validate = local_project._validate

        def replace(*args, **kwargs):
            checked = validate(*args, **kwargs)
            self.path.write_bytes(self.path.read_bytes() + b" ")
            return checked

        with patch.object(local_project, "_validate", side_effect=replace):
            self.call("projects/create", approval, status=409)
        self.assertFalse(self.projects() or list(self.root.glob(".freeze-*")))

    def test_wsl_forwards_only_verified_source_and_redacted_snapshot(self):
        channel = Mock()
        def preview(manifest, **options):
            self.assertEqual(options["ensemble"], self.ensemble)
            self.assertFalse((manifest.parent / self.path.name).exists())
            return {"plan": local_project.preview(read_directory(manifest), site=self.site, **options)}
        channel.preview.side_effect = preview
        channel.create.return_value = {"receipt": {"freeze_id": "f"*64}}
        other = start(self, local_control=True)
        site = studio_projects.Site(None, projects.LIMITS, projects.REQUEST,
                                    channel=channel, ensembles=self.registered)
        other.control.enable_projects("alice", studio_projects.Projects(self.state, {"desk": site}))
        session = dict(server=other, token=other.control.issue("alice"))
        review = self.call("projects/plan", self.body, **session)
        self.call("projects/create", projects.approve(review, self.body), status=201, **session)
        self.assertEqual(channel.preview.call_count, 2)
        self.assertEqual(channel.create.call_args.kwargs["ensemble"], self.ensemble)

    def test_withdrawn_source_blocks_new_work_but_keeps_history_and_cancellation(self):
        review = self.call("projects/plan", self.body)
        record = self.call("projects/create", projects.approve(review, self.body), status=201)
        project = "runs/project/" + record["project_id"]
        plan = self.call(project)
        self.assertTrue(plan["submit"])
        intent = {k: plan[k] for k in ("project_id", "freeze_id", "key", "candidates")}
        intent["confirm"] = True
        closed = self.closed()
        self.assertFalse(self.call(project, **closed)["submit"])
        self.call("runs", intent, status=409, **closed)
        self.assertFalse(self.engine.calls)
        self.call("runs", intent, status=202)
        self.engine.observe("A", "exit", state="exited", outcome="failed", connection="closed",
                            retryable=True, reason="incomplete")
        detail = "runs/" + self.engine.run
        view = self.call(detail, **closed)
        self.assertTrue(view["online"])
        self.assertFalse(view["submit"])
        def subject(row):
            return dict(confirm=True, candidate=row["candidate"], attempt_id=row["attempt_id"],
                        version=row["version"])
        self.call(detail + "/retry", subject(view["attempts"][0]), status=409, **closed)
        self.call(detail + "/cancel", subject(view["attempts"][1]), **closed)
        self.assertEqual(self.engine.calls, ["admit", "query", "cancel"])


class EnsembleBrowser(EnsembleCase):
    @classmethod
    def setUpClass(cls):
        driver = cls.enterClassContext(sync_playwright())
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def test_off_by_default_review_reimport_create_and_reopen_after_rollback(self):
        page = self.browser.new_page(viewport={"width": 1280, "height": 960})
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        events, errors = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: events.append([r.request.method, urlsplit(r.url).path, r.status]))

        def connect(server, token):
            page.goto(server.url + "/wizard")
            page.evaluate("token => window.openProjectWizard(token)", token)
            page.select_option("#site", "desk")

        def capture(name, record):
            self.assertFalse(errors)
            self.assertFalse(self.engine.calls)
            self.assertNotIn(self.token, page.content())
            self.assertNotIn(str(self.path), page.content())
            if folder := os.getenv("STUDIO_ENSEMBLE_EVIDENCE"):
                root = Path(folder)
                root.mkdir(parents=True, exist_ok=True)
                data = dict(record=record, requests=events, calls=self.engine.calls, browser=self.browser.version,
                            launches=subprocess.Popen.call_count, candidates=nmrflow.run_candidate.call_count)
                (root / (name + ".json")).write_text(json.dumps(data, indent=2), encoding="utf8")
                page.screenshot(path=root / (name + ".png"), full_page=True)

        connect(self.server, self.token)
        self.assertEqual(page.input_value("#ensemble"), "")
        page.select_option("#site", "lab")
        expect(page.locator("#ensemble")).to_be_hidden()
        page.select_option("#site", "desk")
        page.select_option("#ensemble", "full")
        page.click("#probe")
        expect(page.locator("#checks")).to_contain_text("unverified")
        self.assertEqual(self.probe.call_args.args[1], "refine-xyz")
        self.assertTrue(self.probe.call_args.kwargs["with_sdf"])
        package = dict(name="case.zip", mimeType="application/zip", buffer=self.raw)
        page.set_input_files("#bundle", package)
        with page.expect_response("**/api/projects/plan") as result:
            page.click("#plan")
        summary = page.locator("#summary dl")
        for text in ("复用", "A", "B", "8 帧", "GFN2", "hartree", "CREST", self.ensemble["sha256"]):
            expect(summary).to_contain_text(text)
        page.check("#confirm")
        expect(page.locator("#create")).to_be_disabled()
        page.check("#acceptChanges")
        expect(page.locator("#create")).to_be_enabled()
        capture("preview", result.value.json())
        page.set_input_files("#bundle", dict(package, name="again.zip"))
        expect(page.locator("#create")).to_be_disabled()
        page.click("#plan")
        expect(summary).to_contain_text("8 帧")
        page.click("#langToggle")
        expect(summary).to_contain_text("8 frames")
        page.check("#acceptChanges")
        page.check("#confirm")
        with page.expect_response("**/api/projects/create") as event:
            page.click("#create")
        self.assertEqual(event.value.status, 201)
        record = event.value.json()
        self.assertEqual(record["plan"]["source"]["sha256"], self.ensemble["sha256"])
        expect(summary).to_contain_text(record["freeze_id"])
        capture("created", record)
        connect(**self.closed())
        expect(page.locator("#ensemble")).to_be_hidden()
        page.fill("#projectId", record["project_id"])
        with page.expect_response("**/api/projects/" + record["project_id"]) as reopened:
            page.click("#reopen")
        self.assertEqual(reopened.value.json(), record)
        expect(summary).to_contain_text(record["freeze_id"])
        expect(summary).to_contain_text(self.ensemble["sha256"])
        page.click("#openTasks")
        expect(page.locator("#runProject")).to_contain_text(record["freeze_id"])
        expect(page.locator("#runConfirm")).to_be_disabled()
        capture("reopened", reopened.value.json())
