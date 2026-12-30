"""B45. Stop intake on a real private Studio ledger, with no external workers."""
from hashlib import sha256
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from ensemble_cases import bundle
from ledger_dispatch import Worker
from managed_contract import ChannelError
from managed_jobs import Session
import local_desktop
from studio_projects import Projects, Site
from test_studio_control import request, start
import test_studio_delivery as delivery
import test_studio_projects as projects


def confirmation(plan):
    return dict(confirm=True, **{k: plan[k] for k in ("project_id", "key", "freeze_id", "candidates")})


def subject(row):
    return dict(confirm=True, **{k: row[k] for k in ("candidate", "attempt_id", "version")})


class StopLocal(delivery.DeliveryFixture):
    @classmethod
    def setUpClass(cls):
        driver = cls.enterClassContext(sync_playwright())
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def host(self, *, policy=True, submit=False, publish=False, sources=()):
        server = start(self, local_control=True)
        control = server.control
        site = Site(lambda: self.site, projects.LIMITS, projects.REQUEST, ensembles=sources)
        control.enable_projects("alice", Projects(self.state, {"desk": site}))
        control.enable_runs("alice", {"desk": self.adapter} if policy else {}, submit=submit, publish=publish)
        return dict(server=server, token=control.issue("alice"))

    def wizard(self, server, token):
        context = self.browser.new_context(service_workers="block")
        self.addCleanup(context.close)
        context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(server.url + "/") else r.abort())
        page = context.new_page()
        page.set_default_timeout(6000)
        page.goto(server.url + "/wizard")
        page.evaluate("t => window.openProjectWizard(t)", token)
        page.select_option("#site", "desk")
        return page

    def local_window(self):
        context = self.browser.new_context(service_workers="block")
        self.addCleanup(context.close)
        context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(self.server.url + "/") else r.abort())
        page = context.new_page()
        page.set_default_timeout(6000)
        service = local_desktop.Assistant(self.control, "alice", lambda: "alice")
        service.setup, service.state = None, self.state
        self.token = self.control.issue("alice", environment=lambda:dict(platform="ubuntu", target="local", rows=[]))
        self.control.mount_local("alice", self.token, self.control._projects["alice"], {"desk":self.adapter},
                                 submit=True, publish=True, verify=lambda *_:True)
        with patch("local_desktop.Assistant", return_value=service):
            local_desktop.bind(page, self.server, "alice", lambda:"alice")
        page.goto(self.server.url + "/wizard")
        page.evaluate("t => window.openProjectWizard(t, true)", self.token)
        page.click("#localAssist summary")
        page.click("[data-local=inspect]")
        expect(page.locator("#localSubmitState")).to_contain_text("已授权")
        page.click("#openTasks")
        page.click("#runList button")
        expect(page.locator("#runId")).to_have_text(self.run_id)
        return page

    def test_same_window_stop_preserves_reservations_and_explicit_cancel(self):
        self.admit()
        plan = self.call("runs/project/" + self.project.name)
        aid = self.row("A")["attempt_id"]
        self.ledger.supervise().reserve(aid, site=self.site, observation=dict(limits=projects.LIMITS))
        held = self.ledger.reservations()
        page = self.local_window()
        calls = []
        page.on("request", lambda req: calls.append(req.method))
        page.click("[data-local=stop]")
        expect(page.locator("#localSubmitState")).to_contain_text("已关闭")
        expect(page.locator("#runId")).to_have_text(self.run_id)
        self.assertEqual(calls, [])
        self.assertEqual(self.ledger.reservations(), held)
        self.call("runs", confirmation(plan), status=409)
        self.assertFalse(self.call(self.path)["submit"])
        page.click('#attempts [data-candidate="B"] [data-action="cancel"]')
        expect(page.locator("#runActionScope")).to_contain_text("取消此尝试 · B")
        self.assertEqual(calls, [])
        with page.expect_response("**/cancel") as response:
            page.click("#runProceed")
        self.assertEqual(response.value.status, 200)
        self.assertEqual(self.row("B")["outcome"], "cancelled")
        self.assertEqual(self.ledger.reservations(), held)
        self.launch.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_same_window_stop_preserves_report_access_without_republishing(self):
        self.admit()
        self.complete()
        self.call(self.path)
        release = dict(confirm=True, prediction=True, expected_version=None)
        version = self.call(self.path + "/publish", release)["delivery"]["local"]
        page = self.local_window()
        expect(page.locator("#publish")).to_be_enabled()
        page.click("[data-local=stop]")
        expect(page.locator("#publish")).to_be_disabled()
        expect(page.locator("#openReport")).to_be_enabled()
        expect(page.locator("#deliveryState")).to_contain_text(version)
        self.call(self.path + "/publish", dict(release, expected_version=version), status=409)
        info = self.call(self.path)["delivery"]
        self.assertFalse(info["enabled"])
        request = dict(confirm=True, sample=info["samples"][0], expected_version=version)
        self.assertTrue(self.call(self.path + "/open", request)["report_id"])
        self.assertEqual(self.before, self.counts())

    def test_stop_intake_keeps_original_lease_and_owner_cancellation(self):
        self.admit()
        plan = self.call("runs/project/" + self.project.name)
        ids = [row["attempt_id"] for row in self.ledger.attempts(self.run_id)]
        self.ledger.supervise().reserve(ids[0], site=self.site, observation=dict(limits=projects.LIMITS))
        held = self.ledger.reservations()
        self.assertEqual([row["attempt_id"] for row in held], [ids[0]])
        self.assertEqual(held[0]["budget"]["memory_bytes"], projects.REQUEST["memory_bytes"])
        self.control.close()
        self.call(self.path, status=403)
        closed = self.host()
        self.call("runs", confirmation(plan), status=409, **closed)
        page = self.wizard(**closed)
        page.click("#openTasks")
        page.click("#runList button")
        expect(page.locator("#runId")).to_have_text(self.run_id)
        for name in "AB":
            card = page.locator(f'#attempts [data-candidate="{name}"]')
            expect(card.locator('[data-action="cancel"]')).to_be_enabled()
            expect(card.locator('[data-action="retry"]')).to_be_disabled()
        page.once("dialog", lambda d: d.accept())
        with page.expect_response("**/cancel") as response:
            page.click('#attempts [data-candidate="B"] [data-action="cancel"]')
        self.assertEqual(response.value.status, 200)
        self.assertEqual(self.ledger.reservations(), held)
        closed["server"].control.close()
        resumed = self.host()
        view = self.call("runs/key/" + plan["key"], **resumed)
        self.assertEqual(view["run_id"], self.run_id)
        self.assertEqual([x["attempt_id"] for x in view["attempts"]], ids)
        a, b = view["attempts"]
        self.assertEqual((a["state"], b["outcome"]), ("reserved", "cancelled"))
        self.call(self.path + "/retry", subject(b), status=409, **resumed)
        self.assertEqual(self.ledger.reservations(), held)
        self.call(self.path + "/cancel", subject(a), **resumed)
        self.assertEqual(self.ledger.reservations(), [])
        self.assertEqual([self.row(c)["outcome"] for c in "AB"], ["cancelled"] * 2)
        self.assertEqual([x["attempt_id"] for x in self.ledger.attempts(self.run_id)], ids)
        self.launch.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_inflight_cancel_keeps_reservation_until_supervisor_confirms_exit(self):
        self.admit()
        aid = self.row("A")["attempt_id"]
        manager = self.ledger.supervise()
        worker = Worker(owner=self.ledger.owner, instance=self.ledger._store.instance, boot_id="fixture",
                        pid=123, start_ticks=100, pgid=123, unit=aid)
        budget = dict(site=self.site, observation=dict(limits=projects.LIMITS))
        manager.reserve(aid, **budget)
        manager.register(aid, worker)
        permit = manager.grant(aid, worker, **budget)

        def monitor(process, *, pulse, authorize):
            self.control.close()
            closed = self.host()
            self.assertFalse(pulse())
            row = self.call(self.path, **closed)["attempts"][0]
            self.assertEqual((row["attempt_id"], row["state"]), (aid, "consumed"))
            self.call(self.path + "/cancel", subject(row), **closed)
            self.assertTrue(pulse())
            closed["server"].control.close()
            reopened = self.host()
            pending = self.call(self.path, **reopened)
            self.assertTrue(pending["attempts"][0]["cancelling"])
            self.assertFalse(pending["actions"]["attempts"][aid]["cancel"]["enabled"])
            self.call(self.path + "/cancel", subject(row), status=409, **reopened)
            self.assertEqual([r["attempt_id"] for r in self.ledger.reservations()], [aid])
            self.assertIsNone(self.row("A")["receipt"])
            with authorize():
                return dict(returncode=-15, empty=True, signals=[dict(signal="SIGTERM")],
                            reaped=[dict(pid=process.pid, returncode=-15)])

        with (patch("managed_unit.arm"), patch("managed_unit.current", return_value=worker),
              patch("managed_unit.matches", return_value=True), patch("managed_jobs._spawn") as spawn,
              patch("managed_unit.monitor", side_effect=monitor)):
            spawn.return_value.pid = 124
            Session(manager, aid, worker).run(permit, **budget)
            spawn.assert_called_once()
        final = self.call(self.path, **self.host())
        self.assertEqual(final["attempts"][0]["outcome"], "cancelled")
        self.assertEqual(final["attempts"][1]["state"], "queued")
        self.assertEqual(self.ledger.reservations(), [])
        self.launch.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_cached_publication_needs_current_policy_to_open(self):
        self.admit()
        self.complete()
        self.call(self.path)
        publish = dict(confirm=True, prediction=True, expected_version=None)
        info = self.call(self.path + "/publish", publish)["delivery"]
        self.control.close()
        body = dict(confirm=True, sample=info["samples"][0], expected_version=info["local"])
        active = self.host()
        with patch("studio_engine.Engine.call", side_effect=ChannelError("timeout")):
            offline = self.call(self.path, **active)
            self.assertFalse(offline["online"])
            self.assertFalse(offline["delivery"]["enabled"])
            self.assertTrue(offline["actions"]["open"]["enabled"])
            self.call(self.path + "/open", body, **active)
        off = self.host(policy=False)
        page = self.wizard(**off)
        page.click("#openTasks")
        page.click("#runList button")
        expect(page.locator("#delivery")).to_contain_text(info["local"])
        expect(page.locator("#openReport")).to_be_disabled()
        expect(page.locator("#publish")).to_be_disabled()
        cached = self.call(self.path, **off)
        self.assertFalse(cached["online"])
        self.assertFalse(cached["delivery"]["enabled"])
        self.assertFalse(cached["actions"]["open"]["enabled"])
        self.call(self.path + "/open", body, status=503, **off)

        view = self.call(self.path, **active)
        self.assertTrue(view["online"])
        self.assertTrue(view["actions"]["open"]["enabled"])
        self.call(self.path + "/publish", dict(publish, expected_version=info["local"]), status=409, **active)
        rid = self.call(self.path + "/open", body, **active)["report_id"]
        preview = self.call("reports/" + rid, **active)
        self.assertTrue(preview["files"])
        server = active["server"]
        headers = [("Host", server.url[7:]), ("Authorization", "Bearer " + active["token"])]
        for key, item in preview["files"].items():
            code, data = request(server, "GET", f"/api/reports/{rid}/files/{key}", headers)
            self.assertEqual(code, 200)
            self.assertEqual(sha256(data).hexdigest(), item["sha256"])
        self.assertEqual(self.before, self.counts())

    def test_project_consent_and_publication_follow_separate_host_permissions(self):
        self.admit()
        self.complete()
        self.control.close()
        raw, ensemble = bundle()
        source = self.root / "original.json"
        source.write_bytes(ensemble["text"].encode())
        sources = {"full": dict(path=str(source), sha256=ensemble["sha256"])}
        body = dict(projects.sample(raw), ensemble="full")
        setup = self.host(sources=sources)
        plan = self.call("projects/plan", body, **setup)
        fresh = self.call("projects/create", projects.approve(plan, body), status=201, **setup)
        action = "runs/project/" + fresh["project_id"]
        send = confirmation(self.call(action, **setup))
        publish = dict(confirm=True, prediction=True, expected_version=None)
        for policy, submit, release, registered in (
            (False, False, False, True), (True, False, False, True),
            (True, True, False, True), (True, False, True, True),
            (True, True, True, False), (True, True, True, True),
        ):
            with self.subTest(policy=policy, submit=submit, publish=release, source=registered):
                session = self.host(policy=policy, submit=submit, publish=release,
                                    sources=sources if registered else {})
                page = self.wizard(**session)
                expect(page.locator("#ensemble")).to_be_visible(visible=registered)
                page.fill("#projectId", fresh["project_id"])
                page.click("#reopen")
                expect(page.locator("#summary")).to_contain_text(fresh["freeze_id"])
                page.click("#openTasks")
                expect(page.locator("#runProject")).to_contain_text(fresh["freeze_id"])
                allowed = submit and registered
                expect(page.locator("#runConfirm")).to_be_enabled(enabled=allowed)
                expect(page.locator("#submitRun")).to_be_disabled()
                if allowed:
                    page.check("#runConfirm")
                    expect(page.locator("#submitRun")).to_be_enabled()
                else:
                    expect(page.locator("#runProject")).to_contain_text("未开放提交")
                    self.call("runs", send, status=409, **session)
                if not registered:
                    self.call("projects/plan", body, status=404, **session)
                if policy:
                    page.click("#runList button")
                    expect(page.locator("#runId")).to_have_text(self.run_id)
                    expect(page.locator("#publish")).to_be_enabled(enabled=release)
                    if not release:
                        expect(page.locator("#delivery")).to_contain_text("未开放发布")
                        self.call(self.path + "/publish", publish, status=409, **session)
                    elif not submit:
                        self.call(self.path + "/publish", publish, **session)
                page.close()
        self.assertEqual(self.before, self.counts())
        self.assertEqual(sha256(source.read_bytes()).hexdigest(), ensemble["sha256"])
        self.assertEqual(len(self.call("runs", **setup)["runs"]), 1)
