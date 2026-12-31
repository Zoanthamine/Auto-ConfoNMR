"""B38. Real offline Chromium with the isolated desktop host."""
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from playwright.sync_api import expect

import desktop_host
from run_pbs_wizard import Desktop, Simulation
from simlab.project_flow import bundle


class RemoteWizardTests(unittest.TestCase):
    def test_unbound_desktop_only_reviews_pbs(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        local = self.enterContext(patch("local_desktop.bind", side_effect=AssertionError("local setup")))
        # Resolve the installed browser before replacing the home directory.
        # Playwright gives this session a fresh disposable browser profile.
        with (desktop_host.session(home / "exports", headless=True) as (bench, windows, _),
              patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)})):
            bench.click('[data-target="pbs"]')
            bench.click("#openEnvironment")
            expect(bench.locator("#environmentHint")).to_contain_text("独立窗口")
            wizard, = windows
            expect(wizard.locator("#recommendation")).to_contain_text("此处不启动连接或提交")
            expect(wizard.locator("#controls")).to_be_hidden()
            expect(wizard.locator("#localAssist")).to_be_hidden()
            self.assertFalse(wizard.locator('[data-action="connect"]').count())
            local.assert_not_called()
            if os.getenv("PBS_VIEW_EVIDENCE"):
                evidence = Path(os.environ["PBS_VIEW_EVIDENCE"])
                evidence.mkdir(parents=True, exist_ok=True)
                wizard.screenshot(path=evidence / "unbound.png", full_page=True)

    def start(self, **options):
        self.out = None
        if os.getenv("PBS_VIEW_EVIDENCE"):
            self.out = Path(os.environ["PBS_VIEW_EVIDENCE"]) / self._testMethodName
            self.out.mkdir(parents=True)

        def bind(page, guard):
            self.page, self.guard = page, guard
            page.set_viewport_size({"width": 1120, "height": 880})
            page.set_default_timeout(6000)
            if self.out:
                page.context.tracing.start(screenshots=True, snapshots=True)
                self.addCleanup(page.context.tracing.stop, path=self.out / "trace.zip")
            self.desktop = Desktop(page, self.sim)

        exports = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.local = self.enterContext(patch("local_desktop.bind", side_effect=AssertionError("local setup")))
        self.blocked = []
        self.bench, windows, _ = self.enterContext(desktop_host.session(
            exports, remote_panel=bind, headless=True, on_blocked=self.blocked.append))
        bench = self.bench
        bench.set_default_timeout(12000)
        self.enterContext(patch.dict(os.environ, {"PATH": ""}))
        for name in ("wsl.exe", "orca"):
            self.assertIsNone(shutil.which(name))
        with bench.expect_response("**/api/import-export") as result:
            bench.set_input_files("#importExportFile", dict(name="example.zip", mimeType="application/zip",
                                                            buffer=bundle()))
        self.assertTrue(result.value.json()["ok"])
        expect(bench.locator("#variants .card")).to_have_count(5)
        if bench.locator("#setupChoices").is_hidden():
            bench.click("#openSetup")
        bench.click('[data-target="pbs"]')
        with bench.expect_download() as download:
            bench.click("#exportZipBtn")
        payload = download.value.path().read_bytes()
        self.bundle_hash = sha256(payload).hexdigest()
        self.sim = self.enterContext(Simulation(payload=payload, **options))
        bench.click("#openEnvironment")
        expect(bench.locator("#environmentHint")).to_contain_text("独立窗口")
        self.assertEqual(windows, [self.page])
        self.assertIsNot(self.page.context, bench.context)
        self.assertEqual(self.page.evaluate("typeof window.requestEnvironment"), "undefined")
        if self.out:
            bench.screenshot(path=self.out / "workbench.png")
        self.frames = []
        self.capture("start")
        self.click("connect")
        view = self.click("preview")
        self.assertTrue(view["reuse"])
        if options.get("missing"):
            self.assertEqual(view["step"], "prepare")
            change, = view["preparation"]["changes"]
            self.assertEqual((change["name"], change["direction"]), ("crest", "site-local"))
            self.assertFalse(self.sim.site.versions or self.sim.op.sent or self.sim.queue)
            self.assertIn("个人目录", self.page.locator("main").inner_text())
            self.click("language")
            self.assertIn("private storage", self.page.locator("main").inner_text())
            self.click("language")
            view = self.click("prepare")
            self.assertIn("private-crest", view["reuse"])
            self.assertEqual(len(self.sim.site.versions), 1)
        else:
            self.assertFalse(self.sim.site.versions)
        self.assertEqual(view["step"], "freeze")
        self.assertEqual(self.sim.op.sent, 0)
        self.assertFalse(self.sim.op.project.exists())
        self.assertIsNone(self.sim.queue)
        self.click("freeze")
        self.assertEqual(self.sim.queue.events(), [])
        self.assertEqual(self.sim.wizard.view()["groups"], [["A", "B"], ["C", "D"], ["E"]])

    def capture(self, action):
        self.assertFalse(self.desktop.requests + self.desktop.failures)
        self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth<=innerWidth"))
        if self.out:
            name = f"{len(self.frames):02}-{action}.png"
            self.page.screenshot(path=self.out / name, full_page=True)
            self.frames.append(name)

    def click(self, action, index=0):
        self.page.locator(f'[data-action="{action}"]').nth(index).click()
        self.guard()
        self.desktop.receive()
        self.capture(action)
        return self.sim.wizard.view()

    def finish(self):
        events = self.sim.queue.events()
        counts = {cmd: sum(e["command"] == cmd for e in events) for cmd in ("qsub", "qstat", "qdel")}
        self.assertEqual(counts["qsub"], 3)
        self.assertEqual([r["candidates"] for r in self.sim.queue.accepted()], [["A","B"], ["C","D"], ["E"]])
        self.assertNotIn("lab.invalid", json.dumps(self.sim.wizard.support()))
        self.local.assert_not_called()
        self.assertFalse(self.blocked)
        admissions = [dict(job_id=r["job_id"], candidates=r["candidates"]) for r in self.sim.queue.accepted()]
        attachments = []
        if self.desktop.report:
            self.assertEqual(self.desktop.report["version"], self.sim.lab.release.version)
            for key, entry in self.desktop.report["files"].items():
                attachment = self.sim.lab.download(key)
                self.assertEqual(entry, dict(name=attachment.name, type=attachment.media,
                                             sha256=sha256(attachment.content).hexdigest(),
                                             size=len(attachment.content)))
                attachments.append(entry)
            self.assertEqual([r["name"] for r in attachments], ["model_shift_results.csv"])
        self.bench.select_option("#studioTarget", "model")
        with self.assertRaises(PermissionError):
            self.guard()
        if self.out:
            summary = dict(frames=self.frames, flow=self.sim.events, calls=counts,
                           requests=self.desktop.requests, errors=self.desktop.failures,
                           bytes=self.sim.lab.bytes, nodes=len(self.sim.nodes), inputs=self.bundle_hash,
                           admissions=admissions, reports=self.sim.lab.status(), attachments=attachments,
                           transfers=self.sim.lab.events, installed=len(self.sim.site.versions))
            (self.out / "result.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
        return counts

    def test_missing_then_normal(self):
        self.start(missing=True)
        self.assertEqual(self.click("submit")["step"], "refresh")
        self.assertEqual(self.click("refresh")["step"], "publish")
        self.assertEqual(len(self.sim.nodes), 3)
        view = self.click("publish")
        self.assertEqual(view["step"], "local")
        self.assertEqual(view["local_version"], view["remote_version"])
        self.assertEqual(view["received"], self.sim.lab.bytes)
        self.sim.lab.online = False
        self.click("local")
        self.assertIn("Simulation", self.page.frame_locator("iframe").locator("h1").inner_text())
        self.assertEqual(self.finish()["qdel"], 0)

    def test_revocation_before_private_install(self):
        with Simulation(missing=True) as sim:
            sim.step("connect")
            self.assertEqual(sim.step("preview")["step"], "prepare")
            peer = sim.site.channel.peer
            sim.site.channel.peer = replace(peer, grants=peer.grants - {"prepare"})
            with self.assertRaises(PermissionError):
                sim.step("prepare")
            self.assertFalse(sim.site.versions or sim.op.sent or sim.queue)
            self.assertFalse(list(sim.site.private_store.folder.iterdir()))

    def test_revocation_during_retrieval(self):
        self.start(interrupt=True)
        self.click("submit")
        self.click("refresh")
        self.assertEqual(self.click("publish")["step"], "resume")
        before = self.sim.lab.bytes
        peer = self.sim.site.channel.peer
        self.sim.site.channel.peer = replace(peer, grants=peer.grants - {"transfer"})
        with self.assertRaises(PermissionError):
            self.click("resume")
        self.desktop.stopped = True
        self.desktop.render()
        self.capture("denied")
        self.assertEqual(self.sim.lab.bytes, before)
        self.assertIsNone(self.sim.lab.ticket)
        self.assertFalse(self.page.locator("iframe").count())
        self.assertEqual(self.finish()["qdel"], 0)

    def test_recovery(self):
        self.start(lost=True, interrupt=True)
        revision = self.sim.wizard.view()["revision"]
        status = self.click("submit")
        self.assertEqual(status["counts"], dict(accepted=1, unknown=1, unsent=1, rejected=0))
        with self.assertRaises(ValueError):
            self.sim.wizard.act("submit", revision)
        self.page.set_viewport_size({"width": 390, "height": 840})
        self.click("language")
        self.assertIn("Verify original receipts", self.page.locator("main").inner_text())
        self.page.set_viewport_size({"width": 1120, "height": 880})
        self.click("language")
        self.click("logout")
        self.click("offline")
        self.assertEqual(self.click("reconcile")["groups"], [["E"]])
        self.assertEqual(len(self.sim.queue.accepted()), 2)
        self.click("submit")
        self.click("refresh")
        prior = self.sim.queue.events()
        self.assertEqual(self.click("publish")["step"], "resume")
        local = self.click("resume")
        self.assertEqual(local["local_version"], local["remote_version"])
        self.assertGreater(local["reused"], 0)
        self.assertGreater(local["received"], 0)
        self.assertEqual(self.sim.lab.bytes, local["received"] + local["reused"])
        self.sim.lab.online = False
        self.click("local")
        self.assertIn("Simulation", self.page.frame_locator("iframe").locator("h1").inner_text())
        self.assertEqual(self.sim.queue.events(), prior)
        self.assertEqual(self.finish()["qdel"], 0)

    def test_restricted(self):
        self.start(scope="none")
        self.click("submit")
        self.click("refresh")
        self.assertEqual(self.click("publish")["step"], "restricted")
        self.assertEqual(self.sim.lab.bytes, 0)
        self.assertFalse(self.page.locator("iframe").count())
        self.assertEqual(self.finish()["qdel"], 0)

    def test_cancel(self):
        self.start()
        self.click("submit")
        impact = self.click("cancel-preview", 1)["impact"]
        self.assertEqual(impact["candidates"], ["C", "D"])
        self.click("back")
        self.assertFalse(any(e["command"] == "qdel" for e in self.sim.queue.events()))
        self.click("cancel-preview", 1)
        before = self.sim.queue.events()
        with self.assertRaises(PermissionError):
            self.sim.complete()
        self.assertEqual(before, self.sim.queue.events())
        self.click("cancel")
        status = self.click("refresh")
        self.assertEqual(status["batches"][1]["cancel"], "confirmed")
        self.assertEqual(len(self.sim.nodes), 2)
        self.assertEqual(self.finish()["qdel"], 1)

    def test_no_implicit_upload(self):
        with Simulation() as sim:
            sim.site.grants = frozenset({"check", "create", "status"})
            sim.step("connect")
            sim.step("preview")
            with self.assertRaises(PermissionError):
                sim.step("freeze")
            self.assertFalse(sim.op.project.exists())
            self.assertEqual(sim.op.sent, 0)

    def test_revoked_before_publication(self):
        with Simulation() as sim:
            sim.step("connect")
            sim.step("preview")
            seal = sim.op.seal

            def expire(folder, final):
                seal(folder, final)
                sim.site.logout()

            sim.op.seal = expire
            with self.assertRaises(PermissionError):
                sim.step("freeze")
            self.assertFalse(sim.op.project.exists())
            self.assertIsNone(sim.queue)

    def test_invalid_node_never_advances_to_success(self):
        with Simulation() as sim:
            for action in ("connect", "preview", "freeze", "submit"):
                sim.step(action)
            sim.site.compute["crest"]["version"] -= 1
            for attempt in range(4):
                with self.assertRaises((ValueError, PermissionError)):
                    sim.complete()
                self.assertEqual(sim.step("refresh")["step"], "refresh")
                self.assertEqual(sim.nodes, [])
            self.assertIsNone(sim.lab.release)


class ReadOnlyWindowTests(unittest.TestCase):
    def test_pinned_desktop_panel_is_read_only_and_closes_on_target_change(self):
        from pbs_readonly import ReadOnlyPanel
        from test_pbs_inspection import FakeRead
        read = FakeRead()
        panel = ReadOnlyPanel(read.wizard)
        self.addCleanup(panel.close)
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with desktop_host.session(home, remote_panel=panel.bind, headless=True) as (bench,windows,_):
            bench.click('[data-target="pbs"]')
            bench.click("#openEnvironment")
            expect(bench.locator("#environmentHint")).to_contain_text("独立窗口")
            view, = windows
            self.assertTrue(view is panel.window)
            self.assertEqual(read.calls, [])
            self.assertEqual(view.evaluate("typeof window.requestEnvironment"), "undefined")
            self.assertEqual(view.url,"about:blank")
            self.assertFalse(view.evaluate("navigator.onLine"))
            def click(action):
                view.locator('[data-action="'+action+'"]').click()
                panel.tick()
            click("connect")
            click("quick")
            expect(view.locator('tbody')).to_contain_text("crest")
            self.assertNotIn("orca",view.locator("tbody").inner_text())
            click("refine")
            click("language")
            expect(view.locator("tbody")).to_contain_text("orca")
            self.assertEqual(read.calls, ["identity","quick","refine"])
            for name in ("submit","cancel","freeze","publish","prepare","transfer"):
                self.assertEqual(view.locator('[data-action="'+name+'"]').count(),0)
            view.set_viewport_size({"width":375, "height":760})
            self.assertTrue(view.evaluate("document.documentElement.scrollWidth<=innerWidth"))
            click("logout")
            self.assertEqual(view.locator("tbody").count(),0)
            click("connect")
            bench.click('[data-target="local"]')
            panel.tick()
            self.assertTrue(view.is_closed())
            self.assertIsNone(panel.model)


class ProjectReviewWindowTests(unittest.TestCase):
    def test_registered_site_and_unfinished_preview(self):
        from pbs_live import ProjectPanel
        from pbs_live_contract import ProjectSession
        from test_pbs_inspection import demo_profile
        from test_pbs_live import GRANT, REG
        from test_pbs_live_station import fixture

        profile = demo_profile()
        tags = [profile.site_tag(), replace(profile, server="second").site_tag()]
        self.assertNotEqual(*tags)
        operations = []

        def call(action, **request):
            operations.append(action)
            if action == "connect":
                return GRANT
            stage = preview if action == "preview" else "frozen"
            return dict(stage=stage, proof="b"*64, files=0, attachments=0)

        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with desktop_host.session(home, headless=True) as (_, _, browser):
            ctx = browser.new_context(offline=True, service_workers="block")
            page = ctx.new_page()
            page.set_default_timeout(4000)

            def click(action):
                page.locator(f'[data-action="{action}"]').click()
                panel.tick()

            def review():
                click("connect")
                page.set_input_files("#structure", dict(name="test.sdf", mimeType="chemical/x-mdl-sdfile",
                                                       buffer=fixture()))
                page.fill("#candidate", "Sample")
                page.select_option("#mode", "refine")
                click("preview")

            for i, tag in enumerate(tags):
                panel = ProjectPanel(lambda: ProjectSession(REG, lambda: 0, call), site_tag=tag)
                panel.bind(page, lambda: None)
                preview = "blocked"
                review()
                for label in ("预览摘要", "Preview digest"):
                    expect(page.locator("main")).to_have_attribute("data-step", "blocked")
                    text = page.locator("body").inner_text()
                    self.assertIn(label, text)
                    self.assertIn("b"*12, text)
                    self.assertNotIn(tags[1-i], text)
                    self.assertEqual(page.locator("[data-action=status],[data-action=submit],[data-action=create]").count(), 0)
                    click("language")
                self.assertIsNone(panel.model.frozen_proof)
                click("logout")
                preview = "review"
                review()
                for step in ("review", "frozen"):
                    if step == "frozen":
                        click("create")
                    expect(page.locator("main")).to_have_attribute("data-step", step)
                    for lang in ("zh-CN", "en"):
                        self.assertEqual(page.locator("html").get_attribute("lang"), lang)
                        for width in (1024, 651, 650, 390):
                            page.set_viewport_size(dict(width=width, height=840))
                            text = page.locator("body").inner_text()
                            self.assertIn(tag, text, (width, lang, step))
                            self.assertNotIn(tags[1-i], text)
                            self.assertNotIn(profile.host, text)
                            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                        click("language")
                panel.close()
                if not i:
                    page = ctx.new_page()
            self.assertEqual(operations, ["connect", "preview", "connect", "preview", "create"] * 2)
            ctx.close()


class LiveProjectWindowTests(unittest.TestCase):
    def test_transfer_review_confirm_and_recheck_in_offline_context(self):
        from pbs_live import ProjectPanel
        from pbs_live_contract import ProjectSession
        from test_pbs_live import GRANT, REG
        from test_pbs_live_station import fixture

        operations = []
        def call(action, **request):
            operations.append((action, request))
            if action == "connect":
                return GRANT
            first_read = sum(op == "status" for op, _ in operations) == 1
            steps = dict(preview="review", create="frozen", submit="accepted",
                         status="awaiting" if first_read else "complete")
            done = steps[action] == "complete"
            return dict(stage=steps[action], proof="b"*64, files=7 if done else 0, attachments=2 if done else 0)

        panel = ProjectPanel(lambda: ProjectSession(REG, lambda: 0, call))
        self.addCleanup(panel.close)
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with desktop_host.session(home, remote_panel=panel.bind, headless=True) as (bench, windows, _):
            bench.click('[data-target="pbs"]')
            bench.click("#openEnvironment")
            expect(bench.locator("#environmentHint")).to_contain_text("独立窗口")
            w, = windows
            self.assertEqual(w.url, "about:blank")
            self.assertFalse(w.evaluate("navigator.onLine"))
            self.assertEqual(w.evaluate("typeof window.requestEnvironment"), "undefined")
            self.assertFalse(operations)

            def click(action):
                w.locator(f'[data-action="{action}"]').click(timeout=4000)
                panel.tick()
                self.assertFalse(w.is_closed())
                return panel.model.view()["step"]

            def pick(data, mode="refine"):
                w.set_input_files("#structure", dict(name="private.sdf", mimeType="chemical/x-mdl-sdfile",
                                                      buffer=data))
                w.fill("#candidate", "Sample")
                w.select_option("#mode", mode)
                return click("preview")

            self.assertEqual(click("connect"), "edit")
            self.assertEqual(pick(b"bad data"), "edit")
            expect(w.locator("[role=alert]")).to_have_count(1)
            sdf = fixture()
            self.assertEqual(pick(sdf, "quick"), "review")
            expect(w.locator("main")).to_contain_text("全部采样构象")
            expect(w.locator("main")).not_to_contain_text("最多 4 个")
            self.assertNotIn("data", operations[-1][1])
            self.assertNotIn("private.sdf", w.content())
            self.assertNotIn(sha256(sdf).hexdigest(), w.content())
            self.assertEqual(click("language"), "review")
            expect(w.locator("main")).to_contain_text("0.667 core-hours")
            expect(w.locator("main")).to_contain_text("all sampled conformers")
            self.assertEqual(click("back"), "edit")
            self.assertEqual(pick(sdf), "review")
            expect(w.locator("main")).to_contain_text("refine up to 1 conformer")
            expect(w.locator("main")).to_contain_text("PBE0/pcSseg-1")
            expect(w.locator("main")).to_contain_text("3000 MB × 2 = 6000 MB")
            self.assertEqual(click("create"), "frozen")
            self.assertEqual(operations[-1][1]["data"], sdf)
            submit = w.locator('[data-action="submit"]')
            expect(submit).to_be_disabled()
            w.evaluate("""() => {
                document.querySelector('#approve').click()
                window.choice = ['submit', Number(document.querySelector('main').dataset.revision)]
            }""")
            panel.tick()
            expect(submit).to_be_disabled()
            w.uncheck("#approve")
            w.check("#approve")
            expect(submit).to_be_enabled()
            submit.evaluate("button => button.click()")
            panel.tick()
            self.assertEqual(operations[-1][0], "create")
            self.assertEqual(click("submit"), "accepted")
            expect(w.locator("main")).to_contain_text("workflow/submissions.tsv")
            expect(w.locator("main")).to_contain_text("提交记录.json")
            expect(w.locator("main")).to_contain_text("pbs-requests.json")
            expect(submit).to_have_count(0)
            self.assertEqual(click("status"), "awaiting")
            expect(w.locator("[role=alert]")).to_contain_text("Do not resubmit")
            expect(w.locator("main")).not_to_contain_text("On-site report verified")
            expect(submit).to_have_count(0)
            self.assertEqual(click("status"), "complete")
            expect(w.locator("main")).to_contain_text("7 files")
            self.assertEqual([a for a, _ in operations],
                             ["connect", "preview", "preview", "create", "submit", "status", "status"])
            self.assertNotIn("data", operations[-3][1])
            bench.click('[data-target="local"]')
            panel.tick()
            self.assertTrue(w.is_closed())
            self.assertIsNone(panel.model)


class ReportWindowTests(unittest.TestCase):
    def test_report_gate_and_offline_reopen(self):
        from pbs_live import ProjectPanel
        from pbs_live_contract import ProjectSession
        from pbs_reports import Reports, Library
        from test_pbs_live import REG
        from test_pbs_report_library import Fixture

        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        host, library = Fixture(home), Library(home / "reports")

        def report_window(page, guard, proof, english):
            return Reports(page.context.new_page(), guard, library, host.call, proof, english)

        panel = ProjectPanel(lambda: ProjectSession(REG, lambda: 0, None), report_window)
        self.addCleanup(panel.close)
        with desktop_host.session(home, remote_panel=panel.bind, headless=True) as (bench, windows, browser):
            bench.click('[data-target="pbs"]')
            bench.click("#openEnvironment")
            expect(bench.locator("#environmentHint")).to_contain_text("独立窗口")
            w, = windows
            w.click('[data-action=reports]')
            panel.tick()
            child = panel.child
            page = child.page
            self.assertFalse(page.evaluate("navigator.onLine"))
            self.assertFalse(host.log)
            page.set_viewport_size({"width": 390, "height": 840})

            def click(op, step):
                page.click("[data-do=" + op + "]", timeout=3500)
                child.tick()
                for _ in range(120):
                    if not child.future:
                        break
                    page.wait_for_timeout(50)
                    child.tick()
                self.assertEqual(child.step, step)
                self.assertFalse(page.locator("[role=alert]").count())
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth<=innerWidth"))

            click("list", "list")
            click("review", "review")
            self.assertNotIn("report-block", host.log)
            page.evaluate("document.querySelector('#accept').click()")
            child.tick()
            expect(page.locator("[data-do=receive]")).to_be_disabled()
            page.check("#accept")
            page.eval_on_selector("[data-do=receive]", "el => el.click()")
            child.tick()
            self.assertNotIn("report-block", host.log)
            click("receive", "report")
            frame = page.frame_locator("#report")
            expect(frame.locator("h1")).to_contain_text("Simulation")
            self.assertEqual(page.locator("#report").get_attribute("sandbox"), "allow-scripts")
            click("file", "report")
            expect(page.locator("#attachment")).to_contain_text("synthetic")
            bench.click('[data-target="local"]')
            panel.tick()
            self.assertTrue(page.is_closed())

            previous = list(host.log)
            ctx = browser.new_context(offline=True)
            page = ctx.new_page()
            child = Reports(page, lambda: None, Library(library.base))
            self.assertFalse(page.locator("[data-do=list]").count())
            click("open", "report")
            expect(page.frame_locator("#report").locator("h1")).to_contain_text("Simulation")
            self.assertEqual(host.log, previous)
            child.close()
            ctx.close()
