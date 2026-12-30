"""B47-03. Synthetic Studio comparison through the managed local publication gate.

DeliveryFixture fakes launch, process identity and exit. External programs receive
fixed replies only. No worker or chemistry executable is started.
"""
from contextlib import nullcontext
import csv
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import zipfile

from playwright.sync_api import expect, sync_playwright
from rdkit import Chem

import managed_host_case
import report_store
from studio_cases import case_zip
from test_portable_project import PEAKS
from test_studio_delivery import DeliveryFixture


def synthetic_orca(project, candidate, stage):
    """Use the frozen geometry unchanged and synthetic shielding from test_sample_replay."""
    mol = Chem.MolFromMolFile(str(project / f"inputs/{candidate}.sdf"), removeHs=False)
    frame = Chem.MolToXYZBlock(mol).splitlines()[2:]
    cores = json.loads((project / "job.json").read_bytes())["cores"]
    lines = ["SYNTHETIC TEST ONLY", "Program Version 7.0.0", "FINAL SINGLE POINT ENERGY -1.1",
             f"Program running with {cores} parallel MPI-processes",
             "CARTESIAN COORDINATES (ANGSTROEM)", "----", *frame, ""]
    if stage == "opt1":
        lines.append("THE OPTIMIZATION HAS CONVERGED")
    elif stage == "freq":
        lines.append("VIBRATIONAL FREQUENCIES")
        lines.extend(f"{i}: {max(i-5, 0)} cm**-1" for i in range(3*len(frame)))
    elif stage in ("nmrNMR_fast", "nmrNMR_acc"):
        lines.extend(["Solvent: ... CHLOROFORM", "CHEMICAL SHIELDING SUMMARY (ppm)"])
        for i, atom in enumerate(mol.GetAtoms()):
            element = atom.GetSymbol()
            if element not in ("C", "H"):
                continue
            value = [173, 144, 122, None, 168][i] if i < 5 else 31 - .15*i
            value += .07*i if stage == "nmrNMR_acc" else 0
            value += (i % 3)*.25 if candidate == "B" else 0
            lines.append(f"{i} {element} {value:.6f}")
    elif stage != "sp":
        raise AssertionError(stage)
    return "\n".join([*lines, "", "ORCA TERMINATED NORMALLY", ""]).encode()


def rows(raw):
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))


class SampleBrowser(DeliveryFixture):
    @classmethod
    def setUpClass(cls):
        driver = cls.enterClassContext(sync_playwright())
        cls.browser = driver.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def finish_locally(self):
        original = managed_host_case.fixed_tool

        def reply(argv, *, cwd, stdout, **options):
            name = Path(argv[0]).name
            if name not in ("orca.exe", "shermo.exe"):
                return original(argv, cwd=cwd, stdout=stdout, **options)
            candidate = sys.argv[-1]
            self.assertTrue(Path(cwd).is_relative_to(self.output / candidate))
            if name == "orca.exe":
                stdout.write(synthetic_orca(self.project, candidate, Path(cwd).name))
            else:
                stdout.write(b"Sum of electronic energy and thermal correction to G: -1.0\n")
            return subprocess.CompletedProcess(argv, 0)

        # Linux library paths cannot contain a Windows drive letter.
        env = patch("site_probes.orca_environment", return_value={}) if sys.platform == "win32" else nullcontext()
        with patch.object(managed_host_case, "fixed_tool", reply), env:
            self.complete()

    def assert_tables(self, experiment, assignments, *, model=False):
        # The public tables use model numbering, unlike the two frozen CSVs.
        names = {"H1": "C1-Me", "H2": "H9/H10"} if model else {}
        self.assertCountEqual([(r["signal"], r["nucleus"], float(r["ppm"])) for r in rows(experiment)],
                              [(names.get(s, s), s[0], ppm) for s, ppm, _ in PEAKS])
        self.assertCountEqual([(r["candidate"], r["signal"], r["atoms"]) for r in rows(assignments)],
                              [(c, names.get(s, s), atoms) for c in "AB" for s, _, atoms in PEAKS])

    def test_merged_peaks_freeze_submit_publish_and_download(self):
        context = self.browser.new_context(service_workers="block", accept_downloads=True)
        self.addCleanup(context.close)
        context.route("**/*", lambda route: route.continue_()
                      if route.request.url.startswith(self.server.url + "/") else route.abort())
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(self.server.url + "/wizard")
        page.evaluate("t=>window.openProjectWizard(t)", self.token)
        page.select_option("#site", "desk")
        page.set_input_files("#bundle", dict(name="synthetic.zip", mimeType="application/zip",
                                              buffer=case_zip("merged")))
        page.click("#plan")
        expect(page.locator("#confirm")).to_be_visible()
        for name in ("acceptChanges", "acceptConcurrency", "confirm"):
            if page.locator("#" + name).is_visible():
                page.check("#" + name)
        expect(page.locator("#create")).to_be_disabled()
        page.check("#acceptExperiment")
        with page.expect_response("**/api/projects/create") as response:
            page.click("#create")
        self.assertEqual(response.value.status, 201)
        created = response.value.json()
        self.assertEqual(created["peaks"], 7)
        project = self.root / created["project_id"]
        freeze = (project / "local-freeze.json").read_bytes()
        self.assertEqual(json.loads(freeze)["freeze_id"], created["freeze_id"])
        self.assert_tables((project / "experiment.csv").read_bytes(), (project / "assignments.csv").read_bytes())
        page.click("#openTasks")
        expect(page.locator("#submitRun")).to_be_disabled()
        self.launch.assert_not_called()
        page.check("#runConfirm")
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/runs")) as response:
            page.click("#submitRun")
        self.assertEqual(response.value.status, 202)
        self.bind(created, response.value.json())
        self.finish_locally()
        page.reload()
        page.evaluate("t=>window.openProjectWizard(t)", self.control.issue("alice"))
        page.click("#openTasks")
        page.click("#runList button")
        expect(page.locator("#runId")).to_have_text(self.run_id)
        expect(page.locator("#prediction")).to_be_enabled()
        expect(page.locator("#prediction")).not_to_be_checked()
        page.once("dialog", lambda dialog: dialog.accept())
        with page.expect_response("**/publish", timeout=45000) as published:
            page.click("#publish")
        self.assertEqual(published.value.status, 200, published.value.text()[:240])
        manifest = report_store.latest(project)
        sample, = manifest["samples"]
        self.assertEqual(sample["shift_status"], "paired_experiment")
        self.assertTrue(sample["paired"])
        version = manifest["version"]
        info, = published.value.json()["delivery"]["sample_contexts"]
        self.assertEqual((info["sample"], info["version"]), (sample["sample"], version))
        self.assertEqual(info["shift_status"], "paired_experiment")
        self.assertIs(info["paired"], True)
        self.assertIs(info["prediction"], False)
        expect(page.locator("#reportSample")).to_have_value(sample["sample"])
        with page.expect_popup() as popup, context.expect_event(
                "response", predicate=lambda r: "/api/reports/" in r.url) as loaded:
            page.click("#openReport")
        report = popup.value
        report.set_default_timeout(10000)
        preview = loaded.value.json()
        self.assertEqual(preview["context"], info)
        for summary in (page.locator("#localReportSummary"), report.locator("#reportSummary")):
            expect(summary).to_contain_text("样品 · " + sample["sample"])
            expect(summary).to_contain_text("版本 · " + version)
            expect(summary).to_contain_text("化学位移 · 按归属表配对")
        frame = report.frame_locator("#preview")
        expect(frame.locator("a[data-file-key]").first).to_be_attached()
        frame.locator("details").evaluate_all("nodes=>nodes.forEach(n=>n.open=true)")
        tables = []
        for name in ("model_experiment.csv", "model_assignments.csv"):
            path = sample["sample"] + "/" + name
            self.assertIn(path, manifest["attachments"].values())
            key, = [k for k, p in preview["paths"].items() if p == path]
            with report.expect_download() as item:
                frame.locator(f'a[data-file-key="{key}"]').first.click()
            self.assertEqual(item.value.suggested_filename, name)
            raw = item.value.path().read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual(digest, manifest["files"][path]["sha256"])
            expect(report.locator("#status")).to_contain_text(path + " · SHA-256 " + digest)
            tables.append(raw)
        self.assert_tables(*tables, model=True)
        report.click("#reportPackage")
        expect(report.locator("#packageDetail")).to_contain_text(version)
        with report.expect_download() as bundle:
            report.click("#packageAccept")
        prefix = f"report-{sample['sample']}-{version}/"
        with zipfile.ZipFile(bundle.value.path()) as archive:
            inventory = archive.read(prefix + "report.sha256").decode().splitlines()
            for name, table in zip(("model_experiment.csv", "model_assignments.csv"), tables, strict=True):
                self.assertEqual(archive.read(prefix + name), table)
                self.assertIn(hashlib.sha256(table).hexdigest() + "  " + name, inventory)
        self.assertEqual((project / "local-freeze.json").read_bytes(), freeze)
        self.assertEqual(self.before, self.counts())
