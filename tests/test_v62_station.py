"""Offline V6.2 registration, review, actual project freeze and publication gates."""
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import v62_request as q
from pbs_live_contract import registration, selection
import test_pbs_live as live
import test_v62_plan as plans


def grant():
    return dict(live.GRANT, modes=["quick", "refine", *q.MODES], node_gib=64, v62_dft_max=6,
                options=[*live.GRANT["options"], dict(cores=8, memory_gb=32, maxcore=3000)])


def expanded():
    g = grant()
    # The 16-core option intentionally follows a smaller allocation.
    return dict(g, v62_cores=[8,12,16], options=[*g["options"],
                dict(cores=16, memory_gb=48, maxcore=2400),
                dict(cores=12, memory_gb=40, maxcore=2400),
                dict(cores=12, memory_gb=36, maxcore=2200)])


def payload(mode="v62_polyol"):
    return json.dumps(dict(format=q.FORMAT, mode=mode, n_dft=6, solvent="dmso",
                           candidate="G1", sdf=plans.structure())).encode()


class Budget(unittest.TestCase):
    def test_portable_id_checked_before_preview(self):
        for cores, preset in ((8, 1), (16, 2), (12, 4)):
            policy = registration(grant() if cores == 8 else expanded())
            fields = q.options("v62", "dmso", 6, cores)
            spec = dict(live.SPEC, preset=preset, **fields)
            version = q.FORMAT if cores == 8 else q.FORMAT_CORES
            plan = dict(format=version, sdf="x\nM  END\n$$$$\n", **fields)
            for name in ("NUL", "Con", "prn", "aUx", "COM9", "lpt1"):
                with self.subTest(candidate=name, cores=cores):
                    self.assertRaises(ValueError, q.decode, json.dumps(dict(plan, candidate=name)).encode())
                    self.assertRaises(ValueError, selection, dict(spec, candidate=name), policy)
            for name in ("Control", "AUX_1", "LPT10", "C" * 24):
                cid, _, decoded = q.decode(json.dumps(dict(plan, candidate=name)).encode())
                self.assertEqual((cid, decoded), (name, fields))
                allocation = selection(dict(spec, candidate=name), policy)
                for key, expected in policy["options"][preset].items():
                    self.assertEqual(allocation[key], expected)

    def test_cpu_scope(self):
        raw = expanded()
        g = registration(raw)
        spec = dict(live.SPEC,mode="v62",solvent="dmso",n_dft=6,preset=2,cores=16)
        self.assertEqual(selection(spec,g)["cores"],16)
        for preset in (3,4):
            self.assertEqual(selection(dict(spec,preset=preset,cores=12),g)["maxcore"],
                             g["options"][preset]["maxcore"])
        for bad in ([],[8,8],[8,True],[8,16.0],[8,24],[1],["8"],"8",None):
            self.assertRaises(ValueError,registration,dict(raw,v62_cores=bad))
        for override in (dict(preset=1),dict(cores=12),dict(cores=16.0),dict(cores=8),dict(cores=True)):
            self.assertRaises(ValueError,selection,dict(spec,**override),g)
        old = dict(raw)
        del old["v62_cores"]
        self.assertRaises(ValueError,selection,spec,registration(old))
        self.assertRaises(ValueError,selection,dict(live.SPEC,cores=16),g)
        raw["options"][2]["memory_gb"] = 32
        self.assertRaises(ValueError,registration,raw)

    def test_registered_only(self):
        g = registration(grant())
        spec = dict(live.SPEC, mode="v62", solvent="dmso", n_dft=6, preset=1)
        self.assertEqual(selection(spec, g)["cores"], 8)
        self.assertRaises(ValueError, selection, spec, live.GRANT)
        self.assertRaises(ValueError, registration, dict(g, options=g["options"][:1]))
        self.assertRaises(ValueError, registration, dict(g, v62_dft_max=True))
        for changes in [dict(mode="quick"),dict(n_dft=7),dict(n_dft=-1),dict(preset=0),
                        dict(solvent="pyridine"),dict(command="anything")]:
            self.assertRaises(ValueError, selection, dict(spec, **changes), g)


@unittest.skipUnless(plans.Chem,"RDKit not installed")
class Station(unittest.TestCase):
    def setUp(self):
        from test_pbs_live_station import PrivateSite
        from pbs_material import describe
        self.lab = a = PrivateSite()
        self.addCleanup(a.doCleanups)
        a.setUp()
        folder = a.src / "config"
        cfg = json.loads((folder / "cluster.json").read_bytes())
        self.launcher = a.root / "launcher"
        self.launcher.write_bytes(b"offline only")
        self.launcher.chmod(0o700)
        cfg["python"] = str(self.launcher)
        cfg["software"].update(xtb=str(a.root / "xtb"),mace_model=str(a.root / "omol"))
        raw = json.dumps(cfg).encode()
        (folder / "cluster.v62.json").write_bytes(raw)
        (folder / "cluster.v62.json").chmod(0o600)
        self.describe = describe
        self.cfg = cfg
        a.data = plans.structure().encode()
        g = grant()
        a.policy.update({k:g[k] for k in ("modes","node_gib","options","v62_dft_max")})
        a.policy.update(input_sha256=[sha256(a.data).hexdigest()],site_sha256=sha256(raw).hexdigest(),
                        v62_python_sha256=sha256(self.launcher.read_bytes()).hexdigest())
        a.install(a.policy)
        a.station = a.open()

    def freeze(self, mode, cores=8):
        import pbs_preflight
        a = self.lab
        if cores != 8:
            g = expanded()
            a.policy.update(options=g["options"],v62_cores=g["v62_cores"])
            a.install(a.policy)
            a.station = a.open()
        preset = {8:1,16:2,12:3}[cores]
        raw = payload(mode)
        if cores != 8:
            raw = json.dumps(dict(json.loads(raw),format=q.FORMAT_CORES,cores=cores)).encode()
            self.assertRaises(ValueError,self.describe,raw,"G1",mode,preset,solvent="dmso",n_dft=6,cores=8)
        a.spec, a.data = self.describe(raw, "G1", mode, preset, solvent="dmso", n_dft=6, cores=cores)
        a.request = dict(seal=a.station.handle("connect", {})["seal"], spec=a.spec)
        req = a.create()
        a.submit.assert_not_called()
        project, = a.root.glob("p-*")
        cfg = json.loads((project / "job.json").read_bytes())
        q.check_job(cfg,q.review(a.spec))
        self.assertEqual(cfg["cores"],cores)
        self.assertEqual(cfg["orca_maxcore_mb"],a.policy["options"][preset]["maxcore"])
        self.assertEqual(cfg["memory_gb"],a.policy["options"][preset]["memory_gb"])
        record=json.loads((project/"preflight.json").read_bytes())
        self.assertEqual(record["receipt"]["v62"].get("cores",8),cores)
        self.assertIn(f"nodes=1:ppn={cores}",record["plan"]["scheduler"])
        self.assertEqual(a.open().handle("preview",a.request)["stage"],"frozen")
        self.assertEqual(cfg["v62"]["N_sph"],60 if mode=="v62_polyol" else 40)
        self.assertEqual(cfg["opt_solvation"],"cpcm" if mode=="v62_polyol" else "none")
        science = pbs_preflight._decks(project,cfg)
        self.assertEqual(science["N_dft"],6)
        self.assertRaises(ValueError, q.check_job, cfg, dict(a.spec,n_dft=5))
        self.assertRaises(PermissionError, a.station.handle, "submit", dict(req,proof="e"*64))
        a.submit.assert_not_called()
        return project,cfg

    def check_terminal(self, project, cfg):
        from test_v62_pipeline import SimulatedRuntime, proxy
        import nmrflow
        import science_runtime
        from pbs_live_status import _report
        from pbs_preflight import _decks
        from pbs_report_site import inspect_project
        from pbs_report_library import Library, Remote, catalog
        from report_publication import publish_pbs
        from runtime_files import pbs_frozen_names

        path = project / "preflight.json"
        record = json.loads(path.read_bytes())
        record["files"] = {k:sha256((project / k).read_bytes()).hexdigest() for k in pbs_frozen_names(project)}
        record["scientific"] = dict(charge=0,multiplicity=1,solvent="dmso",methods=["NMR_fast"],**_decks(project,cfg))
        path.write_bytes(json.dumps(record).encode())
        if os.name == "nt":
            self.enterContext(patch("pbs_report_site.private"))

        cfg = nmrflow.resolve_calculation_paths(cfg, project)
        local = project / "过程文件/G1"
        candidate, = cfg["candidates"]
        _, geom = proxy.reference(Path(candidate["input"]))
        with science_runtime._bind(SimulatedRuntime(geom,cores=cfg['cores'])), patch.object(proxy, "preflight"), \
                patch.object(proxy, "Omol") as model:
            model.return_value.predict.return_value = -10.
            nmrflow.run_candidate(candidate, cfg, local, project)
        # Exercise the real renderer, frozen-project check, transfer and offline cache.
        self.enterContext(patch("nmrflow.run_candidate", side_effect=AssertionError("recomputed")))
        self.enterContext(patch("nmrflow.command", side_effect=AssertionError("new calculation")))
        with patch("report_evidence.render_sample", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                publish_pbs(project, cfg, prediction=True, callback=True)
        self.assertFalse((project / "results/latest.json").exists())
        result = publish_pbs(project, cfg, prediction=True, callback=True)
        with patch("report_evidence.render_sample", side_effect=AssertionError("rerendered")):
            self.assertEqual(publish_pbs(project, cfg, prediction=True, callback=True), result)
        (project / "计算总览.html").write_text("done")
        logs = project / "运行日志"
        logs.mkdir(exist_ok=True)
        (logs/"run_test.log").write_text(f"返回值：0\n{project}\noffline",encoding="utf8")
        files, attachments = _report(project,self.lab.spec,"offline")
        self.assertGreater(files,0)
        self.assertGreater(attachments,0)
        def inspect():
            return inspect_project(project, record["plan"]["owner"]["user"], lambda *_: True)

        proof, mode, source = inspect()
        self.assertEqual(mode, self.lab.spec["mode"])
        row = dict(pin=source.pin, mode=mode, proof=proof)
        self.assertEqual(catalog(lambda op: dict(items=[row]), proof), [row])

        def call(action, **request):
            return json.loads(json.dumps(source.respond(action, request)))

        remote = Remote(call, row)
        self.assertTrue(remote.index["attachments"])
        self.assertTrue(all(n.endswith((".csv", ".svg")) for n in remote.index["attachments"]))
        self.assertTrue(all(str(project).encode() not in data for data in source.content.values()))
        desk = self.lab.root / "desk"
        self.assertEqual(Library(desk).save(remote)["received"], remote.size)
        self.assertEqual(Library(desk).entries(proof)[0]["mode"], mode)
        self.assertIn("V6.2", Library(desk).open(row["pin"], proof).preview()["html"])
        self.lab.submit.assert_not_called()
        record["scientific"]["model_sha256"] = "a"*64
        path.write_bytes(json.dumps(record).encode())
        self.assertRaisesRegex(ValueError, "preflight", inspect)

    def test_standard(self):
        from pbs_live_status import _science
        p, cfg = self.freeze("v62")
        self.check_terminal(p,cfg)
        root = p / "过程文件/G1"
        rows = [dict(id="c0001"),dict(id="c0002")]
        result = dict(candidate="G1", nmr_ids=["c0002","c0001"], records=rows, dft_selected=3,
                      weight_model="orca_shermo_free_energy")
        with patch("pbs_live_status._shielding") as check:
            _science(p,root,self.lab.spec,result)
            self.assertEqual([a.args[-1] for a in check.call_args_list],rows[::-1])
            for ids in ([],["c0001","c0001"],["c0007"]):
                self.assertRaises(PermissionError,_science,p,root,self.lab.spec,dict(result,nmr_ids=ids))
        path = p / "参数预览/NMR_fast.inp"
        path.write_bytes(path.read_bytes().replace(b"nprocs 8",b"nprocs 4"))
        from pbs_preflight import _decks
        self.assertRaises(ValueError,_decks,p,cfg)

    def test_polyol(self):
        self.check_terminal(*self.freeze("v62_polyol"))

    def test_custom_publication(self):
        self.check_terminal(*self.freeze("v62_polyol", 12))

    def test_sixteen_core_publication(self):
        self.check_terminal(*self.freeze("v62", 16))

    def test_sixteen_frozen_grant(self):
        p, cfg = self.freeze("v62",16)
        a = self.lab
        previous = dict(a.request)
        previous["spec"] = dict(a.spec, preset=3, cores=12)
        with self.assertRaises(PermissionError):
            a.open().handle("preview",previous)
        self.assertRaises(ValueError, q.check_job, dict(cfg,cores=8), q.review(a.spec))
        a.install(dict(a.policy,v62_cores=[8,12]))
        with self.assertRaises((ValueError,PermissionError)):
            a.open().handle("preview",a.request)
        a.submit.assert_not_called()

    def test_registration_and_plan_drift(self):
        self.assertRaises(ValueError, self.describe,payload(),"G1","v62",1,solvent="dmso",n_dft=6)
        pinned = json.dumps(dict(json.loads(payload()),format=q.FORMAT_CORES,cores=8)).encode()
        self.assertRaises(ValueError,self.describe,pinned,"G1","v62_polyol",2,solvent="dmso",n_dft=6,cores=16)
        self.launcher.write_bytes(b"changed")
        self.assertRaises(PermissionError, self.lab.open)

    def test_plan_fields_and_structure_before_creation(self):
        """The reviewed choices and exactly one SDF survive the portable handoff."""
        for mode in q.MODES:
            item = json.loads(payload(mode))
            for key in item:
                changed = item.copy()
                del changed[key]
                with self.subTest(mode=mode, missing=key), self.assertRaises(ValueError):
                    q.decode(json.dumps(changed).encode())
            choices = dict(candidate="G1", mode=mode, preset=1, solvent="dmso", n_dft=6)
            for drift in (dict(candidate="G2"), dict(solvent="water"), dict(n_dft=5),
                          dict(mode="v62" if mode == "v62_polyol" else "v62_polyol")):
                with self.subTest(mode=mode, drift=drift), self.assertRaises(ValueError):
                    self.describe(payload(mode), **dict(choices, **drift))
            for invalid in (item["sdf"] * 2, item["sdf"].replace("$$$$", "> <Property>\nx\n\n$$$$"),
                            "not a molecule\nM  END\n$$$$\n"):
                with self.assertRaises(ValueError):
                    self.describe(json.dumps(dict(item, sdf=invalid)).encode(), **choices)
            item["sdf"] = item["sdf"].replace("\n", "\r\n")
            spec, data = self.describe(json.dumps(item).encode(), **choices)
            self.assertEqual(data, self.lab.data)
            self.assertEqual(spec, dict(choices, sha256=sha256(data).hexdigest(), size=len(data), atoms=10))
        self.lab.preflight.assert_not_called()
        self.lab.submit.assert_not_called()

    def test_drift_in_frozen_plan_stops_before_confirmation(self):
        a = self.lab
        project, cfg = self.freeze("v62_polyol")
        req = dict(a.request, proof=a.station.handle("preview", a.request)["proof"])
        original = (project / "job.json").read_bytes()
        for changes in (dict(solvent="water"), dict(hbond_profile="off"),
                        dict(v62=dict(cfg["v62"], N_sph=61)),
                        dict(v62=dict(cfg["v62"], N_dft=5), max_conformers=5)):
            with self.subTest(changes=changes):
                (project / "job.json").write_bytes(json.dumps(dict(cfg, **changes)).encode())
                with self.assertRaises((ValueError, PermissionError)):
                    a.station.handle("submit", req)
                self.assertFalse(list(a.root.glob(".pbs-wizard-*/confirmed.json")))
        (project / "job.json").write_bytes(original)
        self.assertEqual(a.station.handle("preview", a.request)["stage"], "frozen")
        a.submit.assert_not_called()

    def test_lost_confirmation_only_allows_observation(self):
        a = self.lab
        self.freeze("v62")
        proof = a.station.handle("preview", a.request)["proof"]
        request = dict(a.request, proof=proof)
        # PrivateSite replaces the submit boundary with a single lost acknowledgement.
        self.assertRaises(ConnectionError, a.station.handle, "submit", request)
        reopened = a.open()
        for action in ("preview", "status"):
            pending = reopened.handle(action, a.request)
            self.assertEqual((pending["stage"], pending["proof"]), ("unknown", proof))
        self.assertRaises(PermissionError, reopened.handle, "submit", request)
        a.submit.assert_called_once()
        a.preflight.assert_called_once()


@unittest.skipUnless(plans.Chem,"RDKit not installed")
class Window(unittest.TestCase):
    def test_requested_cores_follow_approved_presets(self):
        import desktop_host
        from pbs_live import ProjectPanel
        from pbs_live_contract import ProjectSession
        try:
            from playwright.sync_api import expect
        except ImportError:
            self.skipTest("Playwright not installed")
        events = []
        def call(action, **request):
            events.append((action,request))
            if action == "connect":
                return expanded()
            return dict(stage={"preview":"review", "create":"frozen","submit":"accepted"}[action],
                        proof="e"*64, files=0, attachments=0)
        panel = ProjectPanel(lambda: ProjectSession(live.REG, lambda: 0, call))
        self.addCleanup(panel.close)
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with desktop_host.session(home,remote_panel=panel.bind,headless=True) as (bench,windows,_):
            bench.click('[data-target="pbs"]')
            bench.click('#openEnvironment')
            expect(bench.locator("#environmentHint")).to_contain_text("独立窗口")
            w, = windows
            w.set_default_timeout(6000)
            def click(action):
                w.locator(f'[data-action="{action}"]').click()
                panel.tick()
                return panel.model.view()
            click('connect')
            w.select_option('#mode','v62')
            expect(w.locator('#v62Cores')).to_have_value('8')
            expect(w.locator('#preset')).to_have_value('1')
            w.select_option('#v62Cores','16')
            expect(w.locator('#preset')).to_have_value('2')
            w.select_option('#v62Cores','custom')
            for invalid in ('','1','2','18','1e1','12.0','-12'):
                w.fill('#v62CustomCores',invalid)
                expect(w.locator('[data-action="preview"]')).to_be_disabled()
                expect(w.locator('#coreWarning')).to_be_visible()
            w.fill('#v62CustomCores','12')
            expect(w.locator('#preset')).to_have_value('3')
            w.select_option('#preset','4')
            w.set_input_files('#structure',dict(name='G1.sdf',mimeType='chemical/x-mdl-sdfile',
                                               buffer=plans.structure().encode()))
            self.assertEqual(len(events),1)
            view=click('preview')
            self.assertEqual(view['resources']['core_hours'],4)
            self.assertEqual(view['resources']['maxcore'],2200)
            expect(w.locator('main')).to_contain_text('2200 MB × 12 = 26400 MB')
            self.assertEqual(click('back')['step'],'edit')
            plan = dict(json.loads(payload()),format=q.FORMAT_CORES,cores=16)
            w.set_input_files('#structure',dict(name='G1.json',mimeType='application/json',
                                               buffer=json.dumps(plan).encode()))
            expect(w.locator('#v62Cores')).to_have_value('16')
            expect(w.locator('#preset')).to_have_value('2')
            w.select_option('#v62Cores','8')
            expect(w.locator('[data-action="preview"]')).to_be_disabled()
            w.select_option('#v62Cores','16')
            self.assertEqual(click('preview')['resources']['cores'],16)
            expect(w.locator('main')).to_contain_text('2400 MB × 16 = 38400 MB')
            self.assertEqual(click('create')['step'],'frozen')
            expect(w.locator('[data-action="submit"]')).to_be_disabled()
            w.check('#approve')
            self.assertEqual(click('submit')['step'],'accepted')
            self.assertEqual([x for x,_ in events],['connect','preview','preview','create','submit'])
            self.assertEqual([r['spec']['cores'] for _,r in events[1:]],[12,16,16,16])

    def test_plan_import_and_separate_confirmations(self):
        import desktop_host
        from pbs_live import ProjectPanel
        from pbs_live_contract import ProjectSession
        try:
            from playwright.sync_api import expect
        except ImportError:
            self.skipTest("Playwright not installed")
        events = []

        def call(action, **request):
            events.append((action,request))
            if action == "connect":
                return grant()
            stages = dict(preview="review",create="frozen",submit="accepted")
            return dict(stage=stages[action],proof="e"*64,files=0,attachments=0)

        panel = ProjectPanel(lambda: ProjectSession(live.REG, lambda: 0, call))
        self.addCleanup(panel.close)
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with desktop_host.session(home, remote_panel=panel.bind, headless=True) as (bench, windows, _):
            bench.click('[data-target="pbs"]')
            bench.click("#openEnvironment")
            expect(bench.locator("#environmentHint")).to_contain_text("独立窗口")
            w, = windows

            def click(action):
                w.locator(f'[data-action="{action}"]').click(timeout=4000)
                panel.tick()
                return panel.model.view()["step"]

            self.assertEqual(click("connect"),"edit")
            expect(w.locator("#v62Dft")).to_be_hidden()
            unsupported=dict(json.loads(payload()),format=q.FORMAT_CORES,cores=16)
            w.set_input_files("#structure",dict(name="G16.json",mimeType="application/json",
                                                buffer=json.dumps(unsupported).encode()))
            expect(w.locator("#coreWarning")).to_be_visible()
            expect(w.locator('[data-action="preview"]')).to_be_disabled()
            self.assertEqual([a for a,_ in events],["connect"])
            w.set_input_files("#structure",dict(name="G1.json",mimeType="application/json",buffer=payload()))
            expect(w.locator("#mode")).to_have_value("v62_polyol")
            expect(w.locator("#v62Solvent")).to_have_value("dmso")
            expect(w.locator("#v62Dft")).to_be_visible()
            expect(w.locator("#preset")).to_have_value("1")
            self.assertEqual(click("preview"),"review")
            expect(w.locator("main")).to_contain_text("SPH ≤ 60 → DFT ≤ 6")
            self.assertNotIn("data",events[-1][1])
            self.assertEqual(click("create"),"frozen")
            self.assertEqual(events[-1][1]["data"],plans.structure().encode())
            expect(w.locator('[data-action="submit"]')).to_be_disabled()
            w.check("#approve")
            self.assertEqual(click("submit"),"accepted")
            self.assertEqual([a for a,_ in events],["connect","preview","create","submit"])


class DesktopEntry(unittest.TestCase):
    def test_explicit_registration_only(self):
        import sys
        import desktop_bootstrap as boot
        with patch.object(boot,"prepare"), patch("pbs_live.main",return_value=0) as gui, \
                patch("desktop_host.main") as default:
            with patch.object(sys,"argv",["app"]):
                boot.launch()
                default.assert_called_once()
                gui.assert_not_called()
            with patch.object(sys,"argv",["app","--registration","private.json"]):
                boot.launch()
                gui.assert_called_once()
            with patch.object(sys,"argv",["app","--registration","private.json","--submit"]):
                self.assertRaises(ValueError,boot.launch)
