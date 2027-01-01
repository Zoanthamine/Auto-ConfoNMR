"""Exercise the downloaded Studio file in the PBS form with a synthetic station."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

import test_pbs_live as live
import test_v62_plan as plans
from test_v62_station import expanded, grant, payload
import v62_request as request

try:
    from playwright.sync_api import expect
except ImportError:
    expect = None


def plan_file(raw):
    return dict(name="Example.v62.json", mimeType="application/json", buffer=raw)


def structure_file(name="Diol"):
    return dict(name=name+".sdf", mimeType="chemical/x-mdl-sdfile", buffer=plans.structure().encode())


@unittest.skipUnless(plans.Chem and expect, "Requires RDKit and Playwright")
class Handoff(unittest.TestCase):
    def setUp(self):
        import desktop_host
        from pbs_live import ProjectPanel
        from pbs_live_contract import ProjectSession

        self.calls = []
        self.grant = grant()

        def call(action, **kwargs):
            self.calls.append((action, kwargs))
            if action == "connect":
                return self.grant
            stage = dict(preview="review", create="frozen", submit="accepted")[action]
            return dict(stage=stage, proof="e"*64, files=0, attachments=0)

        self.panel = ProjectPanel(lambda: ProjectSession(live.REG, lambda: 0, call))
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.bench, self.windows, _ = self.enterContext(
            desktop_host.session(home, remote_panel=self.panel.bind, headless=True))
        self.addCleanup(self.panel.close)
        self.bench.set_default_timeout(7000)
        self.bench.click('[data-target="pbs"]')
        expect(self.bench.locator("#pbsProtocol")).to_have_value("v5")
        self.bench.select_option("#pbsProtocol", "v62")

    def click(self, action):
        self.w.click(f'[data-action="{action}"]')
        self.panel.tick()
        return self.panel.model.view()["step"]

    def wizard(self, english=False):
        self.bench.click("#pbsPlanOpen")
        expect(self.bench.locator("#environmentHint")).not_to_be_empty()
        self.w, = self.windows
        self.w.set_default_timeout(5000)
        if english:
            self.click("language")
        self.assertFalse(self.calls)
        self.assertEqual(self.click("connect"), "edit")
        return self.w

    def round_trip(self, mode, sph, english, cores=8):
        p = self.bench
        if english:
            p.click("#langToggle")
        p.select_option("#pbsProtocol", mode)
        if cores != 8:
            self.grant = expanded()
            p.select_option("#pbsCores", "custom" if cores == 12 else str(cores))
            if cores == 12:
                p.fill("#pbsCustomCores", str(cores))
        labels = {"v62": ("普通", "standard"), "v62_polyol": ("多氢键", "multiple H bonds")}
        label = labels[mode][int(english)]
        expect(p.locator("#pbsProtocol option:checked")).to_contain_text(label)
        with p.expect_response("**/api/custom-candidate") as response:
            p.set_input_files("#customFiles", structure_file())
        sdf = response.value.json()["variant"]["sdf_text"].replace("\r\n", "\n")
        p.fill("#pbsCID", "Sample_A")
        p.select_option("#pbsSolvent", "dmso")
        limits = f"SPH ≤ {sph} → DFT ≤ 6"
        expect(p.locator("#pbsPreview")).to_contain_text(limits)
        expect(p.locator("#pbsPlanSave")).to_contain_text("Export" if english else "导出")
        with p.expect_download() as result:
            p.click("#pbsPlanSave")
        self.assertEqual(result.value.suggested_filename, "Sample_A.v62.json")
        raw = result.value.path().read_bytes()
        options = dict(mode=mode, n_dft=6, solvent="dmso")
        if cores != 8:
            options["cores"] = cores
        version = request.FORMAT if cores == 8 else request.FORMAT_CORES
        self.assertEqual(json.loads(raw), dict(format=version, candidate="Sample_A", sdf=sdf, **options))
        self.assertEqual(request.decode(raw), ("Sample_A", sdf.encode(), options))
        self.assertFalse(self.windows)
        w = self.wizard(english)
        w.set_input_files("#structure", plan_file(raw))
        expect(w.locator("#candidate")).to_have_value("Sample_A")
        expect(w.locator("#mode")).to_have_value(mode)
        preset = {8: 1, 16: 2, 12: 4}[cores]
        if cores == 12:
            expect(w.locator("#v62CustomCores")).to_have_value("12")
            # The second approved 12-core option carries a different MaxCore.
            w.select_option("#preset", str(preset))
        expect(w.locator("#preset")).to_have_value(str(preset))
        self.assertEqual(self.click("preview"), "review")
        expect(w.locator("main")).to_contain_text(label)
        expect(w.locator("main")).to_contain_text(limits)
        spec = dict(candidate="Sample_A", preset=preset, atoms=10, size=len(sdf.encode()),
                    sha256=sha256(sdf.encode()).hexdigest(), **options)
        self.assertEqual(self.calls[-1], ("preview", dict(spec=spec, seal=live.SHA)))
        self.assertEqual(self.click("create"), "frozen")
        self.assertEqual(self.calls[-1], ("create", dict(spec=spec, seal=live.SHA, data=sdf.encode(), proof="e"*64)))
        expect(w.locator('[data-action="submit"]')).to_be_disabled()
        w.check("#approve")
        self.assertEqual([a for a, _ in self.calls], ["connect", "preview", "create"])
        self.assertEqual(self.click("submit"), "accepted")
        self.assertEqual(self.calls[-1], ("submit", dict(spec=spec, seal=live.SHA, proof="e"*64)))
        self.assertEqual(len(self.calls), 4)

    def test_standard_chinese(self):
        self.round_trip("v62", 40, False)

    def test_polyol_english(self):
        self.round_trip("v62_polyol", 60, True)

    def test_sixteen_core_polyol_chinese(self):
        self.round_trip("v62_polyol", 60, False, 16)

    def test_custom_core_same_cpu_distinct_memory_english(self):
        self.round_trip("v62", 40, True, 12)

    def test_single_selection_and_portable_name(self):
        p = self.bench
        p.set_input_files("#customFiles", [structure_file(), structure_file("Other")])
        expect(p.locator("#variants .card")).to_have_count(2)
        save = p.locator("#pbsPlanSave")
        expect(save).to_be_disabled()
        p.locator("#variants input[type=checkbox]").last.uncheck()
        expect(save).to_be_enabled()
        for name in ["NUL", "con", "lPt1", "COM9", "PRN", "Aux"]:
            p.fill("#pbsCID", name)
            self.assertTrue(save.is_disabled(), name)
        p.fill("#pbsCID", "Control")
        expect(save).to_be_enabled()

    def test_feedback_tracks_language_and_current_plan(self):
        p = self.bench
        p.set_input_files("#customFiles", structure_file())
        with p.expect_download():
            p.click("#pbsPlanSave")
        expect(p.locator("#pbsFeedback")).to_contain_text("已导出")
        p.click("#langToggle")
        expect(p.locator("#pbsFeedback")).to_contain_text("Exported")
        p.select_option("#pbsProtocol", "v62_polyol")
        expect(p.locator("#pbsFeedback")).to_be_empty()

    def test_changing_or_clearing_file_removes_imported_options(self):
        w = self.wizard()
        w.fill("#candidate", "Manual")
        w.select_option("#mode", "refine")
        for replacement in (structure_file(), [], None):
            w.set_input_files("#structure", plan_file(payload()))
            expect(w.locator("#candidate")).to_have_value("G1")
            if replacement is None:
                w.dispatch_event("#structure", "cancel")
            else:
                w.set_input_files("#structure", replacement)
            expect(w.locator("#candidate")).to_have_value("Manual")
            expect(w.locator("#mode")).to_have_value("refine")
            expect(w.locator("#preset")).to_have_value("0")
            expect(w.locator("#v62Dft")).to_be_hidden()
        self.assertEqual(w.locator("#structure").evaluate("i => i.files.length"), 0)
        self.assertEqual(len(self.calls), 1)

    def test_unavailable_protocol_cannot_fall_back_to_station_default(self):
        self.grant["modes"].remove("v62_polyol")
        w = self.wizard(english=True)
        w.set_input_files("#structure", plan_file(payload("v62")))
        expect(w.locator("#candidate")).to_have_value("G1")
        w.set_input_files("#structure", plan_file(payload("v62_polyol")))
        expect(w.locator("#planError")).to_be_visible()
        expect(w.locator('[data-action="preview"]')).to_be_disabled()
        expect(w.locator("#candidate")).to_have_value("Sample1")
        w.set_input_files("#structure", structure_file())
        expect(w.locator("#planError")).to_be_hidden()
        expect(w.locator('[data-action="preview"]')).to_be_enabled()
        self.assertEqual(len(self.calls), 1)

    def test_invalid_or_over_budget_json_is_not_previewed(self):
        w = self.wizard()
        defaults = json.loads(payload())
        for raw in (b"{", json.dumps(dict(defaults, n_dft=7)).encode(),
                    json.dumps(dict(defaults, candidate="NUL")).encode(),
                    json.dumps(dict(defaults, solvent="pyridine")).encode()):
            w.set_input_files("#structure", plan_file(raw))
            expect(w.locator("#planError")).to_be_visible()
            expect(w.locator('[data-action="preview"]')).to_be_disabled()
            expect(w.locator("#candidate")).to_have_value("Sample1")
        w.set_input_files("#structure", plan_file(payload()))
        expect(w.locator("#candidate")).to_have_value("G1")
        expect(w.locator("#planError")).to_be_hidden()
        self.assertEqual(len(self.calls), 1)

    def test_late_plan_read_cannot_overwrite_a_newer_structure(self):
        w = self.wizard()
        # Delay only the local file read. The event listener and form remain unmodified.
        w.evaluate("""() => {
            const read = File.prototype.text;
            File.prototype.text = function() {
                const content = read.call(this);
                return new Promise(resolve => {
                    window.finishRead = () => resolve(content);
                    window.lateRead = content;
                });
            };
        }""")
        w.set_input_files("#structure", plan_file(payload()))
        expect(w.locator('[data-action="preview"]')).to_be_disabled()
        w.set_input_files("#structure", structure_file())
        w.evaluate("async () => {await window.lateRead; window.finishRead()}")
        expect(w.locator("#candidate")).to_have_value("Sample1")
        expect(w.locator("#mode")).to_have_value("quick")
        expect(w.locator('[data-action="preview"]')).to_be_enabled()
        self.assertEqual(len(self.calls), 1)

    def test_plan_drift_stops_before_preview(self):
        w = self.wizard()
        for name, value in (("candidate", "Another"), ("mode", "v62"), ("v62Dft", "3"),
                            ("v62Solvent", "chloroform")):
            with self.subTest(field=name):
                w.set_input_files("#structure", plan_file(payload()))
                expect(w.locator("#candidate")).to_have_value("G1")
                if name in ("mode", "v62Solvent"):
                    w.select_option("#"+name, value)
                else:
                    w.fill("#"+name, value)
                self.assertEqual(self.click("preview"), "edit")
                expect(w.locator("main")).to_contain_text("未上传")
                self.assertEqual(len(self.calls), 1)
