"""B46/B47. Confirm only the reviewed synthetic inputs. No external tools or jobs."""
from hashlib import sha256
import json
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

import local_project
from portable_archive import read_zip
from site_probes import fingerprint
from studio_cases import case_zip
from test_portable_import import zipped
import test_studio_projects as projects


class InputReview(projects.Fixture):
    def test_summary_tracks_validated_tables_without_copying_observations(self):
        for case, status, carbon, proton, with_j, assigned, grouped, locks in (
                ("merged", "assigned", 4, 3, 0, 7, 2, (0, 0)),
                ("split", "assigned", 4, 4, 2, 8, 1, (2, 0)),
                ("four", "assigned", 4, 0, 0, 4, 0, (0, 0)),
                ("pending", "pending", 4, 3, 0, 0, 0, (0, 0)),
                ("zero", "no_peaks", 0, 0, 0, 0, 0, (0, 0))):
            with self.subTest(case=case):
                raw = case_zip(case)
                preview = self.call("projects/plan", projects.sample(raw))
                self.assertEqual(preview["peaks"], carbon + proton)
                self.assertEqual(preview["input_review"], dict(
                    status=status, nuclei=dict(C=carbon, H=proton), with_j=with_j, assignments=2 * assigned,
                    candidates=[dict(id=cid, assigned=assigned, grouped=grouped, locked=locked)
                                for cid, locked in zip("AB", locks, strict=True)]))
                self.assertNotIn("input_review", preview["plan"])
                self.assertNotIn("1.400000000000000123", json.dumps(preview))
                self.assertEqual(preview["plan"]["input_sha256"],
                                 {k: sha256(v.encode()).hexdigest() for k, v in read_zip(raw).items()})
        self.assertFalse(self.projects())

    def test_same_counts_with_different_atom_map_requires_new_review(self):
        original, changed = (projects.sample(case_zip(case)) for case in ("merged", "renumbered"))
        preview = self.call("projects/plan", original)
        other = self.call("projects/plan", changed)
        self.assertEqual(preview["input_review"], other["input_review"])
        reply = self.call("projects/create", projects.approve(preview, changed), status=409)
        self.assertIn("input_sha256.assignments.csv", {row["field"] for row in reply["differences"]})
        approval = projects.approve(preview, original)
        self.call("projects/create", dict(approval, input_review=other["input_review"]), status=400)
        self.call("projects/create", dict(approval, accept_experiment=False), status=409)
        self.assertFalse(self.projects())

    def test_bad_tables_and_unrelated_target_inputs_are_rejected(self):
        files = self.files.copy()
        files["assignments.csv"] = files["assignments.csv"].replace("9;10", "9;11")
        self.assertNotEqual(files, self.files)
        self.call("projects/plan", dict(projects.sample(), **zipped(files)), status=400)
        self.probe.assert_not_called()
        real = local_project.preview

        def inconsistent(*args, **kwargs):
            plan = real(*args, **kwargs)
            plan["input_sha256"]["assignments.csv"] = "f" * 64
            return plan

        body = projects.sample(case_zip("merged"))
        preview = self.call("projects/plan", body)
        with patch.object(local_project, "preview", side_effect=inconsistent):
            self.call("projects/plan", body, status=400)
            self.call("projects/plan", projects.sample(), status=400)
            self.call("projects/create", projects.approve(preview, body), status=409)
        self.assertFalse(self.projects())

    def test_freeze_and_private_receipt_agree_on_normalized_csv_files(self):
        files = read_zip(case_zip("split"))
        files["experiment.csv"] = "\ufeff" + files["experiment.csv"]
        body = dict(projects.sample(), **zipped(files))
        preview = self.call("projects/plan", body)
        created = self.call("projects/create", projects.approve(preview, body), status=201)
        self.assertEqual(created["input_review"], preview["input_review"])
        project = created["project_id"]
        self.assertEqual(self.call("projects/" + project), created)
        for name in ("experiment.csv", "assignments.csv"):
            data = (self.root / project / name).read_bytes()
            self.assertEqual(data, files[name].removeprefix("\ufeff").encode())
            self.assertEqual(sha256(data).hexdigest(), preview["plan"]["input_sha256"][name])
        path, = self.state.glob("*-" + project + ".json")
        saved = json.loads(path.read_bytes())
        saved["record"]["input_review"]["candidates"][0]["locked"] = 0
        path.write_bytes(json.dumps(saved).encode())
        self.assertEqual(self.call("projects/" + project, status=409)["error"], "record_changed")


class InputReviewBrowser(projects.Fixture):
    @classmethod
    def setUpClass(cls):
        driver = cls.enterClassContext(sync_playwright())
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        super().setUp()
        context = self.browser.new_context(service_workers="block", viewport={"width": 390, "height": 800})
        self.addCleanup(context.close)
        context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(self.server.url + "/")
                      else r.abort())
        self.page = context.new_page()
        self.page.set_default_timeout(8000)
        self.page.goto(self.server.url + "/wizard")
        self.page.evaluate("token => window.openProjectWizard(token)", self.token)
        self.page.select_option("#site", "desk")
        self.box = self.page.locator("#inputReview")

    def load(self, case):
        self.page.set_input_files("#bundle", dict(name="same.zip", mimeType="application/zip",
                                                  buffer=case_zip(case)))
        expect(self.box).to_have_count(0)
        expect(self.page.locator("#create")).to_be_disabled()
        with self.page.expect_response("**/api/projects/plan") as result:
            self.page.click("#plan")
        expect(self.box).to_be_visible()
        return result.value.json()

    def test_replacing_same_named_bundle_clears_review_and_consent(self):
        page, box = self.page, self.box
        data = self.load("split")
        expect(box).to_contain_text("¹³C · 4 / ¹H · 4")
        expect(box).to_contain_text("含 J 值的峰（Hz） · 2")
        expect(box.locator("tbody tr")).to_have_text(["A812", "B810"])
        box.locator("summary").click()
        for name in ("experiment.csv", "assignments.csv"):
            expect(box).to_contain_text(name + " · " + data["plan"]["input_sha256"][name])
        self.assertTrue(box.evaluate("node => node.scrollWidth <= node.clientWidth"))
        page.check("#acceptExperiment")
        page.check("#confirm")
        page.click("#langToggle")
        expect(box).to_contain_text("CH₂ locked rows")
        expect(box).to_contain_text("Assignment rows · 16")
        self.load("pending")
        expect(box).to_contain_text("The peaks are unassigned")
        expect(box.locator("table")).to_have_count(0)
        expect(box.locator("code")).to_have_count(1)
        for field in ("#acceptExperiment", "#confirm"):
            expect(page.locator(field)).not_to_be_checked()
        self.load("zero")
        expect(page.locator("#acceptExperiment")).to_be_hidden()
        expect(box).to_contain_text("No peak or assignment table supplied")
        expect(box.locator("code")).to_have_count(0)
        self.assertFalse(self.projects())

    def test_old_receipt_keeps_original_peak_count_and_unknown_assignment_status(self):
        body = projects.sample(case_zip("merged"))
        review = self.call("projects/plan", body)
        record = self.call("projects/create", projects.approve(review, body), status=201)
        key = record["project_id"]
        self.page.fill("#projectId", key)
        self.page.click("#reopen")
        expect(self.box).to_contain_text("归属行数 · 14")
        # Model a receipt written before input reviews existed, preserving its valid digest.
        path, = self.state.glob("*-" + key + ".json")
        del record["input_review"]
        legacy = dict(record=record, digest=fingerprint([path.name.split("-")[0] + "-", record]))
        original = json.dumps(legacy).encode()
        path.write_bytes(original)
        self.page.click("#reopen")
        expect(self.box).to_contain_text("此记录缺少峰表核对摘要")
        expect(self.box.locator("table")).to_have_count(0)
        expect(self.page.locator("#summary").get_by_text("7", exact=True)).to_be_visible()
        self.assertEqual(path.read_bytes(), original)
