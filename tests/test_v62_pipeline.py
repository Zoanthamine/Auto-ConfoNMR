"""Offline V6.2 tests. Only synthetic molecules and simulated program replies."""
from contextlib import ExitStack
import html
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import diagnostic_report
import nmrflow
import orca7
import project_config_reader
import project_options
import project_render
import protocol_options
import science_runtime
import v62_protocol as v

try:
    from rdkit import Chem
    from rdkit.Chem import AllChem
    import v62_proxy as proxy
    import v62_geometry as geometry
except ImportError:
    Chem = None


def config(layer=False, **kwargs):
    template = json.loads((ROOT/'job.example.json').read_text(encoding='utf8'))
    template['candidates'] = [dict(id='A', input='inputs/A.sdf')]
    template['software'].update(xtb='/x/xtb', mace_model='/x/omol')
    settings = project_options.project_settings(task_preset='economy_nmr',
                                                hbond_profile='polyol' if layer else 'off')
    c = project_options.project_config(template, settings)
    v.configure(c, **kwargs)
    project_options.validate_config(c)
    return c


class ProtocolTests(unittest.TestCase):
    def test_crest_thread_reports_and_legacy_receipts(self):
        log = 'CPUs / threads : 12\ncpus/THREADS\t:\t12\n'
        v.check_crest_threads(log, 12)
        for bad in ('', 'CPUs / threads : \n8', 'CPUs / threads : 8.5', 'CPUs / threads : -8'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'expected 8'):
                v.check_crest_threads(bad, 8)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stage = root/'sampling/crest_v4'
            stage.mkdir(parents=True)
            (stage/'run.log').write_text('CREST terminated normally')
            receipt = stage/'receipt.json'
            receipt.write_text(json.dumps(dict(argv=['crest', '-T', '8'])))
            v.validate_cached_threads(root, dict(config=dict(cores=8)))
            with self.assertRaisesRegex(ValueError, 'expected 16, reported missing'):
                v.validate_cached_threads(root, dict(config=dict(cores=16)))
            (stage/'run.log').write_text('CPUs / threads : 16')
            with self.assertRaisesRegex(ValueError, 'expected 8, reported 16'):
                v.validate_cached_threads(root, dict(config=dict(cores=8)))

    def test_budget_and_roundtrip(self):
        for layer, n, m in [(False, 15, 40), (True, 20, 60)]:
            cfg = config(layer)
            self.assertEqual((cfg['v62']['N_dft'], cfg['v62']['N_sph']), (n, m))
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root/'job.json').write_text(json.dumps(cfg), encoding='utf8')
                (root/'project.ini').write_text(project_render.settings_text(cfg), encoding='utf8')
                _, loaded, _ = project_config_reader.read_project(root, rules=nmrflow.project_rules())
                self.assertEqual(loaded, cfg)
                project_render.preview_inputs(root, cfg, ROOT)
                self.assertIn('LooseOpt', (root/'参数预览/ORCA_粗优化_模板_含坐标占位符.inp').read_text())
                self.assertIn('DEFGRID3 Freq', (root/'参数预览/ORCA_补救频率_模板_含坐标占位符.inp').read_text())
        self.assertEqual(config(True, N_dft=23)['v62']['N_sph'], 69)
        self.assertEqual(config(N_dft=23)['v62']['N_sph'], 46)
        for kw in (dict(N_dft=0), dict(N_sph=3), dict(N_dft=True), dict(loose_opt_window_kcal=float('nan'))):
            with self.assertRaises(ValueError):
                config(**kw)

    def test_frozen_inventory_never_accepts_partial_module_sets(self):
        import pbs_report_site as site
        import runtime_files
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            wf = root/'workflow'
            names = runtime_files.runtime_paths(pbs=True) | {'config/cluster.json', 'cluster_runtime.sh',
                                                             'resources/isostat'}
            for legacy in (True, False):
                recorded = {}
                for name in names:
                    if legacy and name.startswith('v62_'):
                        continue
                    path = wf/name
                    path.parent.mkdir(exist_ok=True, parents=True)
                    data = b'fixture'
                    if name == 'runtime_files.py':
                        data = (ROOT/name).read_bytes()
                        if legacy:
                            data = data.replace(b'v62_protocol v62_geometry v62_proxy v62_dft_funnel\n', b'')
                    path.write_bytes(data)
                    recorded[str(Path(name))] = site.sha256(data).hexdigest()
                owner = {'site': recorded[str(Path('config/cluster.json'))]}
                def check(kind='refine'):
                    receipt = {'workflow_sha256': site.fingerprint(recorded), 'kind': kind}
                    resources = {n: recorded[str(Path(n))] for n in runtime_files.report_resource_paths()
                                 if str(Path(n)) in recorded}
                    site._check_workflow(root, recorded, receipt, owner, resources)
                check()
                if legacy:
                    for mode in ('v62', 'v62_polyol'):
                        with self.assertRaisesRegex(ValueError, 'workflow'):
                            check(mode)
                    recorded['v62_geometry.py'] = site.sha256(b'fixture').hexdigest()
                else:
                    check('v62')
                    check('v62_polyol')
                    recorded.pop('v62_geometry.py')
                with self.assertRaises(ValueError):
                    check()

    def test_no_protocol_downgrade_or_unsupported_switch(self):
        for key, value in [('protocol', 'AutoConfoNMR_V5.0'), ('sampling_auto_fallback', True),
                           ('charge', 1), ('cores', 1), ('sp_solvation', 'other')]:
            with self.assertRaises(ValueError):
                project_options.validate_config(dict(config(), **{key: value}))
        with self.assertRaisesRegex(ValueError, 'COSMO-RS'):
            nmrflow.orca_input(config(True, sp_solvation='cosmors'))

    def test_no_external_gfn2_marker_on_v62_sdf(self):
        for layer in (False, True):
            with self.assertRaisesRegex(ValueError, 'GFN2'):
                project_options.validate_config(dict(config(layer), input_energy_model='gfn2'))

    def test_cli_budget_strict_and_managed_grant_unchanged(self):
        import project_console
        import v62_request
        for layer in (False, True):
            cfg = dict(config(layer), cores=16)
            project_options.validate_config(cfg)
            plan = v62_request.options('v62_polyol' if layer else 'v62', cfg['solvent'], cfg['v62']['N_dft'])
            with self.assertRaisesRegex(ValueError, 'managed'):
                v62_request.check_job(cfg, plan)
            for invalid in (-1, 0, 1, 1000001, True, 16., '16'):
                with self.subTest(cores=invalid), self.assertRaises(ValueError):
                    v.validate(dict(cfg, cores=invalid))
            with self.assertRaisesRegex(ValueError, 'MaxCore'):
                project_options.validate_config(dict(cfg, memory_gb=24))
        with self.assertRaises(ValueError):
            project_console.prepare(None, [], _pbs_target=object(), cores=16)

    def test_routes(self):
        for layer in (True, False):
            cfg = config(layer)
            sp = nmrflow.orca_input(cfg)
            self.assertIn('smd true', sp)
            self.assertNotIn('CPCM(', sp)
            self.assertIn('CPCM(', orca7.deck(cfg, 'NMR_fast'))
            self.assertNotIn('smd', orca7.deck(cfg, 'NMR_fast').lower())
            for variant, route in [('opt1', 'DEFGRID1 LooseOpt'), ('opt2', 'B97-3c Opt'),
                                   ('opt3', 'DEFGRID3 TightOpt'), (None, 'B97-3c Freq')]:
                name = '03_orca_opt_tem1.inp' if variant else '04_orca_freq_tem.inp'
                text = nmrflow.orca_opt_freq_input(ROOT/'resources'/name, cfg, variant=variant)
                self.assertIn(route, text)
                self.assertEqual('CPCM(' in text, layer)
                self.assertNotIn('smd', text.lower())

    def test_held_slots_and_saturation(self):
        pool = [dict(id=str(i), proxy_e=i/v.KCAL, sph_kcal=t) for i, t in enumerate([2., None, -1.])]
        selected, audit = v.rank_proxy(pool, 3)
        self.assertEqual([x['id'] for x in selected], ['2', '1', '0'])
        self.assertTrue(audit['funnel_saturated'])
        self.assertIsNone(v.rank_proxy(pool, 2)[1]['deltaG_proxy_N'])
        self.assertIsNone(v.rank_proxy(pool, 4)[1]['deltaG_proxy_N'])

    def test_polyol_open_and_missing_topology(self):
        rows = [dict(id=i, proxy_rank=i, proxy_g=i/v.KCAL, hb_pattern=((1, 2),)) for i in range(1, 9)]
        rows[3]['proxy_g'] = None
        rows[6]['hb_pattern'] = ()
        rows[7]['hb_pattern'] = ((2, 3),)
        kept, _ = v.stratify(rows, 6)
        self.assertEqual([r['id'] for r in kept], [1, 2, 3, 4, 5, 7])
        rows[7]['proxy_g'] = 7/v.KCAL
        kept, audit = v.stratify(rows, 6)
        self.assertEqual([r['id'] for r in kept], [1, 2, 3, 4, 7, 8])
        self.assertEqual(audit['selected_patterns'], 3)

    def test_energy_edges(self):
        rows = [dict(opt_energy=e/v.KCAL, D_hb=h) for e, h in [(0, 1), (4.5, 2), (5.5, 0), (5.51, 0)]]
        self.assertEqual(len(v.loose_gate(rows, 4.5, False)), 2)
        self.assertEqual(len(v.loose_gate(rows, 4.5, True)), 3)
        points = [dict(id=i, sp_energy=e/v.KCAL, endpoint_sph_kcal=t)
                  for i, (e, t) in enumerate([(0, 0), (3.8, 0), (4., None), (4.1, None)])]
        self.assertEqual(len(v.endpoint_gate(points)), 2)
        self.assertEqual(len(v.endpoint_gate(points, 4.)), 3)

    def test_small_weights_only_after_95_percent(self):
        rows = [dict(id=i, gibbs_hartree=i*.0001, weight=w)
                for i, w in enumerate([.944]+[.008]*7)]
        chosen, covered = v.select(rows)
        self.assertEqual(len(chosen), 2)
        self.assertAlmostEqual(covered, .952)
        self.assertAlmostEqual(sum(r['nmr_weight'] for r in chosen), 1.)

    def test_polyol_scoring_and_workbook(self):
        from openpyxl import load_workbook
        from polyol import assess_weights
        from shift_statistics import dp4plus, sts
        import v5_workbook
        cfg = config(True)
        params = orca7.parameters(cfg)
        method = 'NMR_fast'
        data, states, raw, audits = {}, {}, [], {}
        for label, error in [('A', .1), ('B', 6.)]:
            data[label] = []
            states[label] = dict(records=[dict(id='c1', gibbs_hartree=-10., sp_energy=-10.1),
                                           dict(id='c2', gibbs_hartree=-10., sp_energy=-10.1)],
                                 nmr_ids=['c1', 'c2'])
            for i, ppm in enumerate((12., 21., 39., 40., 55., 62., 73., 82.), 1):
                shield = 187.727-ppm+(-1)**i*error
                data[label].append(dict(nucleus='C', atoms=str(i), signal='C'+str(i), shielding=shield,
                                        experimental_ppm=ppm, hybridization='sp3',
                                        carbon_type='sp3-CH2/CH/C', heavy_atom=''))
                for name, dx in [('c1', -1.), ('c2', 1.)]:
                    raw.append(dict(method=method, candidate=label, atom=i, conformer=name,
                                    shielding_ppm=shield+dx*(i % 2)))
            audits[label] = dict(ensemble_total=10, B2=8, GFN2=6, D=5, A=4, freq=3, valid=2, K=2,
                                 coverage=1., deltaG_proxy_N=.9, gap_unavailable=None,
                                 flags=['funnel_saturated'], HB_populations={'0':.5,'1':.5,'2+':0.},
                                 stages=dict(SMD=dict(wall_s=1800,allocated_core_h=4)))
        dp = dp4plus(data, params['dp4'][method])
        st = sts(data, params['sts'][method])
        stats = {'dp4plus_'+method: dict(result=dp, nuclei=dp['nuclei'], parameter_key=method),
                 'sts_'+method: dict(result=st, parameter_key=method)}
        result = assess_weights({method:data}, states, raw, stats, params, {}, temperature=298.15)
        v.review_weights(result, stats)
        self.assertEqual(result['perturbation']['usable_draws'], 200)
        self.assertIn('weight_sensitive', result)
        with tempfile.TemporaryDirectory() as folder:
            v5_workbook.workbook_exports(cfg, {method:data}, Path(folder), stats, audits=audits,
                                         polyol=dict(weight_robustness=result))
            book = load_workbook(Path(folder)/(method+'_comparison.xlsx'), read_only=True)
            try:
                self.assertEqual(book['V6.2 审计']['L2'].value, .5)
                self.assertEqual(book['V6.2 用时']['D2'].value, 4)
            finally:
                book.close()

    def test_weight_and_carbon_alerts(self):
        probs = dict(C_scaled=dict(A=30, B=70), C_combined=dict(A=80, B=20))
        for rate in (.799, .80):
            review = dict(status='pass', perturbation=dict(usable_draws=200, dp4_win_rate=rate, sts_win_rate=.9))
            v.review_weights(review, dict(dp4plus_NMR_fast=dict(result=dict(probabilities_percent=probs))))
            self.assertTrue(review['scaled_combined_conflict'])
            self.assertEqual(review['weight_sensitive'], rate < .80)


class SimulatedRuntime:
    resources = ROOT/'resources'
    resume = True
    ensemble = None

    def __init__(self, geom, fail_rescue=False, cores=8):
        self.cores = cores
        self.geom = geom
        self.fail_rescue = fail_rescue
        self.calls = []

    def begin(self, *args):
        pass

    def check(self, *args):
        pass

    def check_sampling(self, *args):
        pass

    def command(self, argv, cwd, log, env=None, stdin=None):
        self.calls.append(cwd.name)
        if '--v4' in argv:
            assert argv[argv.index('-T')+1] == str(self.cores)
            assert env['OMP_NUM_THREADS'] == f'{self.cores},1'
            assert env['CREST_EXTXYZ'] == '0' and '--noextxyz' in argv and '--gfn2//gfnff' in argv
            (cwd/'crest_conformers.xyz').write_text(proxy.xyz_text(self.geom, 'energy= -10.0')
                                                    +proxy.xyz_text(self.geom, '-10.0'))
            (cwd/'crest.energies').write_text('1 0 42\n2 0 99\n')
            log.write_text(f'Version 3.1.0\nCPUs / threads : {self.cores}\n'
                           'Static metadynamics (sMTD)\nCREST terminated normally')
        elif '-E' in argv:
            log.write_text('Shermo 2.4.1\nSum of electronic energy and thermal correction to G: -9.8')
        else:
            assert env['OMP_NUM_THREADS'] == str(self.cores)
            if '--version' not in argv:
                assert argv[argv.index('-P')+1] == str(self.cores)
            text = 'xtb version 6.6.1\nnormal termination of xtb\nTOTAL ENERGY -10. Eh\n'
            if '--version' not in argv:
                text += f'omp threads : {self.cores}\n'
            if '--alpb' in argv:
                text += 'GFN2-xTB/ALPB '+argv[argv.index('--alpb')+1]+'\n'
            if '--opt' in argv or '--bhess' in argv:
                (cwd/'xtbopt.xyz').write_text(proxy.xyz_text(self.geom, 'energy: -10.0'))
                text += 'GEOMETRY OPTIMIZATION CONVERGED\n'
            if '--bhess' in argv:
                assert '--alpb' not in argv
                text += 'Biased Numerical Hessian\n'
                (cwd/'vibspectrum').write_text(''.join(f'{i+1} {0 if i < 6 else 500}\n'
                                                      for i in range(3*len(self.geom))))
            log.write_text(text)

    def run_orca(self, cfg, inp, directory, log):
        name = directory.name
        self.calls.append(name)
        text = 'Program Version 7.0.0\nFINAL SINGLE POINT ENERGY -10.0\n'
        text += 'CARTESIAN COORDINATES (ANGSTROEM)\n----\n'
        text += '\n'.join(' '.join(map(str, a)) for a in self.geom)+'\n\n'
        if name.startswith('opt'):
            text += 'THE OPTIMIZATION HAS CONVERGED\n'
        if name.endswith('freq'):
            assert ('DEFGRID3 Freq' in inp.read_text()) == (name == 'rescue_freq')
            sign = -1 if name == 'freq' or self.fail_rescue else 1
            text += 'VIBRATIONAL FREQUENCIES\n'
            text += ''.join(f'{i}: {0 if i < 6 else sign*500} cm**-1\n' for i in range(3*len(self.geom)))
        if name.startswith('nmr'):
            text += 'Solvent: ... '+cfg['solvent'].upper()+'\nCHEMICAL SHIELDING SUMMARY (ppm)\n'
            text += ''.join(f'{i} {a[0]} 20\n' for i, a in enumerate(self.geom) if a[0] in ('C', 'H'))
        log.write_text(text+'ORCA TERMINATED NORMALLY\n')



@unittest.skipIf(Chem is None, 'Requires RDKit, SciPy and NumPy')
class OfflinePipeline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root/'A.sdf'
        mol = Chem.AddHs(Chem.MolFromSmiles('OC[C@H](O)C'))
        self.assertEqual(AllChem.EmbedMolecule(mol, randomSeed=432), 0)
        with Chem.SDWriter(str(self.path)) as writer:
            writer.write(mol)
        self.mol, self.geom = proxy.reference(self.path)

    def test_stereo_and_nontransitive(self):
        reflected = [[s, -x, y, z] for s, x, y, z in self.geom]
        self.assertFalse(geometry.check_frame(self.mol, reflected)['valid'])
        frames = {i: self.geom for i in range(3)}
        energies = {i: .15*i/v.KCAL for i in frames}
        self.assertEqual(geometry.cluster(self.mol, frames, energies), {0: 0, 1: 0, 2: 2})
        self.assertEqual(geometry.cluster(self.mol, frames, energies, True), {0: 0, 1: 1, 2: 2})

    def test_complete_v5_ensemble_cannot_be_relabelled_v62(self):
        from ensemble_cases import bundle
        from portable_archive import read_zip
        import verified_ensemble
        raw, ensemble = bundle()
        files = read_zip(raw)
        old = dict(input_energy_model='gfn2', candidates=[dict(id=cid, input=f'inputs/{cid}.xyz')
                                                          for cid in ('A', 'B')])
        for layer in (False, True):
            with self.assertRaisesRegex(ValueError, 'V6.2'):
                verified_ensemble.verify(ensemble, files, dict(config(layer), **old))

    def test_cli_and_snapshot(self):
        import project_console
        root = self.root/'new'
        site = json.loads((ROOT/'config/cluster.example.json').read_bytes())
        site['resource_bundle'] = str(self.root)
        site['software'].update(xtb='/tools/xtb', mace_model='/tools/omol')
        (self.root/'isostat').write_text('dummy')
        argv = ['project_console.py', 'prepare', str(root), '--inputs', str(self.path),
                '--protocol', 'v6.2', '--hbond-profile', 'polyol', '--n-dft', '22']
        with patch.object(project_console, 'load_site', return_value=site), patch.object(sys, 'argv', argv):
            project_console.main()
        _, cfg, _ = project_console.sync(root, write=False)
        self.assertEqual(cfg['v62']['N_sph'], 66)
        self.assertTrue((root/'workflow/v62_proxy.py').is_file())
        self.assertTrue((root/'workflow/v62_dft_funnel.py').is_file())
        self.assertIn('V6.2', (root/'计算方案.md').read_text(encoding='utf8'))

    def test_timeout_must_be_explicit(self):
        import progress_status
        cfg = config()
        cfg['candidates'].append(dict(id='B', input='B.sdf'))
        science_runtime.save(self.root/'A/sampling/crest_status.json', dict(stage='crest_v4', status='normal'))
        self.assertFalse(progress_status.snapshot(self.root, cfg, self.root)['asymmetric_timeout'])
        science_runtime.save(self.root/'B/sampling/crest_v4/timeout.json', dict(stage='crest_v4', status='timeout'))
        self.assertTrue(progress_status.snapshot(self.root, cfg, self.root)['asymmetric_timeout'])

    def test_solvent_recommendation(self):
        cfg = config()
        cfg['candidates'][0]['input'] = str(self.path)
        self.assertFalse(protocol_options.conformer_risk_warnings(cfg, self.root))
        cfg['solvent'] = 'dmso'
        self.assertIn('--hbond-profile polyol', protocol_options.conformer_risk_warnings(cfg, self.root)[0])

    def test_incompatible_software_and_gc(self):
        with self.assertRaisesRegex(ValueError, '6.6.1'):
            proxy.check_xtb('xtb version 6.7.1')
        with self.assertRaisesRegex(ValueError, 'sMTD'):
            proxy.read_crest(self.root, 'Version 3.1.0 CREST terminated normally '
                            'Static metadynamics (sMTD) Genetic crossing (GC)', cores=8)

    def test_crest_thread_failure_stops_before_gfn2_and_rejects_resume(self):
        for layer in (False, True):
            for i, (cores, report, reason) in enumerate((
                    (16, 'CPUs / threads : 8', 'reported 8'),
                    (16, 'CPUs / threads : 16\nCPUs / threads : 8', 'reported 16, 8'),
                    (16, '', 'reported missing'), (8, '', 'reported missing'))):
                with self.subTest(layer=layer, report=report, cores=cores):
                    cfg = dict(config(layer), cores=cores)
                    cfg['candidates'][0]['input'] = str(self.path)
                    run = self.root/f'case-{layer}-{i}'/'A'
                    port = SimulatedRuntime(self.geom, cores=cores)
                    original = port.command

                    def altered(argv, cwd, log, **kwargs):
                        original(argv, cwd, log, **kwargs)
                        if '--v4' in argv:
                            log.write_text(log.read_text().replace(f'CPUs / threads : {cores}', report))

                    with science_runtime._bind(port), patch.object(proxy, 'preflight'), \
                            patch.object(port, 'command', altered):
                        for _ in range(2):
                            with self.assertRaisesRegex(ValueError, f'expected {cores}, {reason}'):
                                nmrflow.run_candidate(cfg['candidates'][0], cfg, run, self.root)
                            self.assertEqual(port.calls, ['xtb_version', 'crest_v4'])
                            self.assertFalse((run/'sampling/crest_status.json').exists())
                            self.assertIn(report, (run/'sampling/crest_v4/run.log').read_text())
                            self.assertFalse(nmrflow.candidate_complete(run))

    def test_wrong_sph_thread_count(self):
        cfg = dict(config(), cores=16)
        reply = 'xtb version 6.6.1\nnormal termination of xtb\nBiased Numerical Hessian\n'
        for count in ('8', '16\nomp threads : 8', ''):
            with patch.object(proxy, '_stage', return_value=reply+'omp threads : '+count), self.assertRaises(ValueError):
                proxy.xtb(cfg, self.root, self.geom, 'sph')

    def test_omol_uses_requested_threads(self):
        from unittest.mock import MagicMock
        import hashlib
        torch = MagicMock()
        model = torch.load.return_value.double.return_value.eval.return_value
        model.heads, model.embedding_specs = ['omol'], ['total_spin', 'total_charge']
        data = self.path.read_bytes()
        with patch.dict(sys.modules, torch=torch), patch.object(proxy, '_memory'), \
                patch.object(proxy, 'MODEL_SHA256', hashlib.sha256(data).hexdigest()):
            for cores in (8, 16):
                torch.get_num_threads.return_value = cores
                proxy.Omol(self.path, cores)
                torch.set_num_threads.assert_called_with(cores)
            torch.get_num_threads.return_value = 8
            with self.assertRaisesRegex(ValueError,'OMol thread'):
                proxy.Omol(self.path, 16)

    def calculate(self, layer, fail=False, cores=8):
        cfg = dict(config(layer), cores=cores)
        project_options.validate_config(cfg)
        cfg['candidates'][0]['input'] = str(self.path)
        run = self.root/'A'
        port = SimulatedRuntime(self.geom, fail, cores)
        with ExitStack() as stack:
            stack.enter_context(science_runtime._bind(port))
            stack.enter_context(patch.object(proxy, 'preflight'))
            model = stack.enter_context(patch.object(proxy, 'Omol'))
            model.return_value.predict.return_value = -10.
            for _ in range(2):
                nmrflow.run_candidate(cfg['candidates'][0], cfg, run, self.root)
                self.assertTrue(nmrflow.candidate_complete(run))
        model.assert_called_once_with(cfg['software']['mace_model'], cores)
        self.assertEqual(port.calls.count('opt3'), 1)
        self.assertEqual(port.calls[-4:], ['rescue_freq', 'rescue_sp', 'shermo', 'nmrNMR_fast'])
        manifest = json.loads((run/'conformers.json').read_text())
        self.assertEqual(manifest['nmr_ids'], ['c0001'])
        self.assertEqual(manifest['config']['cores'], cores)
        audit = json.loads((run/'v62_audit.json').read_bytes())
        counts = manifest['v62_summary']['counts']
        self.assertEqual((counts['rescue_opt'], counts['rescue_freq'], counts['rescue_sp']), (1,1,1))
        self.assertEqual(manifest['v62_summary']['rescue'], audit['rescue'])
        self.assertEqual(audit['rescue'][0]['final_min_cm1'], 500.)
        self.assertTrue(audit['rescue'][0]['recovered'])
        for timing in manifest['v62_summary']['stages'].values():
            self.assertAlmostEqual(timing['allocated_core_h'], timing['wall_s']*cores/3600)
        self.assertAlmostEqual(sum(manifest['v62_summary']['HB_populations'].values()), 1.)
        data = dict(v62=dict(A=manifest['v62_summary']))
        self.assertIn('V6.2', diagnostic_report._v62_section(data, html.escape))
        import postprocess
        postprocess.export(cfg, self.root, self.root)
        status = json.loads((self.root/'exports/comparison_status.json').read_bytes())
        self.assertEqual(status['v62']['A']['K'], 1)
        (run/'sampling/crest_v4/crest.energies').write_text('changed')
        self.assertFalse(nmrflow.candidate_complete(run))

    def test_plain_chain_and_cached_evidence(self):
        self.calculate(False)

    def test_polyol_chain_and_cached_evidence(self):
        self.calculate(True)

    def test_sixteen_core_standard(self):
        self.calculate(False, cores=16)

    def test_sixteen_core_polyol(self):
        self.calculate(True, cores=16)

    def test_failed_rescue_is_visible(self):
        with self.assertRaisesRegex(ValueError, 'No valid'):
            self.calculate(True, True)
        audit = json.loads((self.root/'A/v62_audit.json').read_text())
        self.assertIn('lowE_imag_dropped', audit['flags'])
        self.assertIn('lowest_smd_dropped', audit['flags'])
        attempt, = audit['rescue']
        self.assertEqual((attempt['initial_smd_rank'], attempt['initial_min_cm1'], attempt['final_min_cm1']),
                         (1, -500., -500.))
        self.assertEqual(attempt['gate'], 'nonpositive_frequency')
        self.assertFalse(attempt['recovered'])
        self.assertEqual(audit['counts']['rescue_sp'], 0)
        self.assertFalse((self.root/'A/conformers/c0001/rescue_sp').exists())
        self.assertFalse(nmrflow.candidate_complete(self.root/'A'))
