"""B47. A managed local report identifies one verified sample and its public files."""
import hashlib
import json
import unittest
from unittest.mock import Mock

from playwright.sync_api import expect, sync_playwright

import report_origin
import report_store
from studio_delivery import Delivery, sample_contexts
import test_studio_delivery as delivery


class ContextTests(unittest.TestCase):
    def test_whitelist_requires_explicit_consistent_evidence(self):
        version = "release_" + "a" * 32
        modules = dict(j="paired_experiment", noe="unpaired_for_sample", ecd="private", private="disabled")
        sources = {k: dict(status=v, path="private") for k, v in modules.items()}
        for shift, paired in [("paired_experiment", True), ("auto_sorted_unassigned", True),
                              ("assignment_required", False), ("theory_only", False), ("disabled", False)]:
            with self.subTest(shift=shift):
                row = dict(sample="one", shift_status=shift, paired=paired, module_status=modules)
                evidence = dict(row, prediction=False, module_evidence=sources, root="private")
                manifest = dict(version=version, samples=[row], inputs=dict(prediction=False, samples=[evidence]))
                context, = sample_contexts(manifest)
                self.assertEqual(context, dict(sample="one", version=version, shift_status=shift, paired=paired,
                                               prediction=False, module_status=dict(j="paired_experiment",
                                                                                  noe="unpaired_for_sample")))
                self.assertNotIn("private", json.dumps(context))
                for changed in (dict(paired=not paired), dict(paired=int(paired)), dict(shift_status="private")):
                    invalid, = sample_contexts(dict(manifest, samples=[dict(row, **changed)]))
                    self.assertIsNone(invalid["shift_status"])
                    self.assertIsNone(invalid["paired"])
                for release, sample in ((True, True), (True, False), (False, True), (False, None)):
                    manifest["inputs"]["prediction"], evidence["prediction"] = release, sample
                    invalid, = sample_contexts(manifest)
                    self.assertIsNone(invalid["prediction"])
                    self.assertIsNone(invalid["shift_status"])
                    self.assertIsNone(invalid["paired"])
                    self.assertEqual(invalid["module_status"], {})
        legacy = dict(sample="one")
        unknown, = sample_contexts(dict(version=version, samples=[legacy], inputs=dict(samples=[legacy])))
        self.assertEqual(unknown, dict(sample="one", version=version, prediction=None, shift_status=None,
                                       paired=None, module_status={}))

    def test_pending_transfer_never_projects_the_new_source_as_local(self):
        config = dict(candidates=[dict(id="A")])
        freeze = "f" * 64
        engine = Mock(scope=dict(project="demo", freeze_id=freeze))
        ports = engine.reports.return_value
        record = dict(project_id="demo", freeze_id=freeze, plan=dict(source=config))
        adapter = Delivery(engine, record)

        def release(name, letter):
            row = dict(sample=name, shift_status="paired_experiment", paired=True)
            inputs = dict(authority="managed", config=config, freeze_id=freeze, prediction=False,
                          samples=[dict(row, prediction=False)],
                          candidates={"A": dict(attempt="a"*32, seal="b"*64, manifest="c"*64)})
            return dict(version="release_" + letter*32, samples=[row], inputs=inputs,
                        input_sha256=report_origin.fingerprint(inputs))

        ports.transfer.manifest.return_value = release("remote", "b")
        ports.versions.latest.return_value = None
        self.assertEqual(adapter.status(False)["sample_contexts"], [])
        ports.versions.latest.return_value = release("local", "a")
        state = adapter.status(False)
        self.assertEqual(state["state"], "transfer_required")
        context, = state["sample_contexts"]
        self.assertEqual((context["sample"], context["version"]), ("local", state["local"]))
        self.assertNotEqual(state["local"], state["source"])
        engine.publish.assert_not_called()
        ports.transfer.transfer.assert_not_called()


class ManagedViewer(delivery.DeliveryFixture):
    @classmethod
    def setUpClass(cls):
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def test_paths_and_hashes_distinguish_same_named_attachments(self):
        self.admit()
        self.complete()
        self.call(self.path)
        state = self.call(self.path + "/publish", dict(confirm=True, prediction=True, expected_version=None))
        local = state["delivery"]
        context, = local["sample_contexts"]
        self.assertIs(context["prediction"], True)
        self.assertIs(context["paired"], False)
        manifest = report_store.latest(self.project)
        self.assertEqual(context["version"], manifest["version"])
        request = dict(confirm=True, sample=context["sample"], expected_version=local["local"])
        identifier = self.call(self.path + "/open", request)["report_id"]
        preview = self.call("reports/" + identifier)
        self.assertEqual(preview["context"], context)
        self.assertEqual(preview["paths"].keys(), preview["files"].keys())
        self.assertEqual(set(preview["paths"].values()), set(manifest["attachments"].values()))
        page = self.browser.new_page(accept_downloads=True, service_workers="block")
        self.addCleanup(page.close)
        page.set_default_timeout(8000)
        page.goto(self.server.url + "/viewer")
        launch = "([id, token, en]) => window.openReport(id, token, en)"
        page.evaluate(launch, [identifier, self.token, True])
        summary, status = page.locator("#reportSummary"), page.locator("#status")
        for label in (context["sample"], local["local"], "Prediction only", "Chemical shifts · Disabled"):
            expect(summary).to_contain_text(label)
        frame = page.frame_locator("#preview")
        self.assertEqual(frame.locator("body").evaluate("() => self.origin"), "null")
        frame.locator("details").evaluate_all("nodes => nodes.forEach(n => n.open=true)")
        for cid in "AB":
            path = f'{context["sample"]}/module_exports/conformers/{cid}/populations.csv'
            key, = [k for k, name in preview["paths"].items() if name == path]
            with page.expect_download() as event:
                frame.locator(f'a[data-file-key="{key}"]').first.click()
            self.assertEqual(event.value.suggested_filename, "populations.csv")
            sha = hashlib.sha256(event.value.path().read_bytes()).hexdigest()
            self.assertEqual(sha, manifest["files"][path]["sha256"])
            expect(status).to_have_text("Verified " + path + " · SHA-256 " + sha)
        self.assertNotIn(self.token, page.content())
        self.assertNotIn(str(self.root), page.content())
        page.evaluate(launch, [identifier, self.control.issue("bob"), False])
        expect(status).to_contain_text("无法打开报告")
        expect(summary).to_be_empty()
        self.assertNotIn(local["local"], page.content())
        self.assertNotIn(local["local"], page.title())
        self.assertEqual(self.before, self.counts())
