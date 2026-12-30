"""B38. Real offline Chromium with the isolated desktop host."""
import json
import os
from pathlib import Path
import unittest

from run_pbs_wizard import Desktop, Simulation, sync_playwright


class RemoteWizardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def start(self, **options):
        self.sim = self.enterContext(Simulation(**options))
        context = self.browser.new_context(offline=True, service_workers="block",
                                           viewport={"width": 1120, "height": 880})
        self.addCleanup(context.close)
        self.out = None
        if os.getenv("PBS_VIEW_EVIDENCE"):
            self.out = Path(os.environ["PBS_VIEW_EVIDENCE"]) / self._testMethodName
            self.out.mkdir(parents=True)
            context.tracing.start(screenshots=True, snapshots=True)
            self.addCleanup(context.tracing.stop, path=self.out / "trace.zip")
        self.page = context.new_page()
        self.page.set_default_timeout(6000)
        self.desktop = Desktop(self.page, self.sim)
        self.frames = []
        self.capture("start")
        self.click("connect")
        self.click("preview")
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
        self.desktop.receive()
        self.capture(action)
        return self.sim.wizard.view()

    def finish(self):
        events = self.sim.queue.events()
        counts = {cmd: sum(e["command"] == cmd for e in events) for cmd in ("qsub", "qstat", "qdel")}
        self.assertEqual(counts["qsub"], 3)
        self.assertEqual([r["candidates"] for r in self.sim.queue.accepted()], [["A","B"], ["C","D"], ["E"]])
        self.assertNotIn("lab.invalid", json.dumps(self.sim.wizard.support()))
        if self.out:
            summary = dict(frames=self.frames, flow=self.sim.events, calls=counts,
                           requests=self.desktop.requests, errors=self.desktop.failures,
                           bytes=self.sim.lab.bytes, nodes=len(self.sim.nodes))
            (self.out / "result.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
        return counts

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
