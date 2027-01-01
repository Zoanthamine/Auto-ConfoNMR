#!/usr/bin/env python3
"""Stage-isolated AutoConfoNMR workflow. Python 3.12; numpy required."""
import argparse
import csv
import hashlib
from importlib import import_module
import json
import calibration_profiles
import v62_protocol
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import NamedTuple
import annpra_nmr
from pbs_qstat import classify_job
from project_config_reader import require_pbs_project
import science_runtime
from science_runtime import command, digest, require, run_orca, save
from protocol_options import cluster_options, coupling_mode, method_map, validate_choices
from task_requirements import quick_conformers, requirements
import orca7

import project_options
import science_formats
from project_options import validate_optimization
from science_config import (
    ROOT, CH2_PAIRING_MODES, CH2_SHIFT_CONFIDENCE_PPM, base_calculation_config,
    calculation_config, format_locked_ch2_sites, is_additive_config_extension,
    is_truthy_ch2_lock, manifest_matches_config, parse_locked_ch2_carbons,
    resolve_calculation_paths, resolve_ch2_pairing, select_primary_method,
)
from science_formats import (
    ELEMENTS, NUMBER, ORCA_OPT_ENGINES, _orca_frequencies, _orca_last_cartesian,
    artifact_stem, ensemble_energy, gaussian_read, geometry_text, orca_ecd_read,
    orca_opt_freq_input, orca_read, rms, select_ensemble, shermo_gibbs, shermo_settings,
    xyz_blocks, xyz_read, xyz_text,
)


def _resources():
    return science_runtime.resources(ROOT / "resources")


def project_rules():
    """Bind the installed scientific policy, never a module supplied by a project."""
    import module_options
    import protocol_options
    import solvent_options
    from project_config_reader import Rules
    return Rules(module_options, protocol_options, solvent_options, validate_config,
                 calibration_profiles.profile_path, resolve_calculation_paths, calculation_config,
                 is_additive_config_extension, CH2_PAIRING_MODES, format_locked_ch2_sites,
                 resolve_ch2_pairing)


def candidate_complete(run, expected_identity=None, *, for_reuse=False):
    """Read-only status accepts historical evidence. Incompatible reuse must stop, not enqueue."""
    manifest = run/'conformers.json'
    audit = None
    try:
        state = json.loads((run/'state.json').read_text(encoding='utf-8'))
        if not (isinstance(state, dict) and state.get('status') == 'complete' and manifest.is_file()
                and ('conformers_sha256' not in state or state['conformers_sha256'] == digest(manifest))):
            return False
        if v62_protocol.enabled(state.get('identity', {}).get('config', {})):
            if not state.get('conformers_sha256'):
                return False
            result = json.loads(manifest.read_text(encoding='utf8'))
            audit = v62_protocol.verify(run, result)
        if expected_identity is not None:
            identity = state.get('identity', {})
            if not all((calculation_config(identity[key]) == calculation_config(value) if key == 'config'
                        else identity[key] == value) for key, value in expected_identity.items()):
                return False
    except (KeyError, OSError, TypeError, ValueError):
        return False
    if for_reuse and audit is not None:
        v62_protocol.require_reusable(run, result, audit)
        if 'rescue_policy' not in audit:
            _review_legacy_orca(run, result, audit)
    return True


def _review_legacy_orca(run, manifest, audit):
    """Recheck pre-policy logs without launching tools or rewriting receipts."""
    paths = audit['artifacts']
    cfg = manifest['config']
    accepted = {row['id'] for row in manifest['records']}
    checked = set()

    def log_for(directory, stage):
        log = directory/(artifact_stem(directory, cfg, 'Orca', stage)+'.log')
        require(log.relative_to(run).as_posix() in paths, 'Missing historical ORCA log')
        return log

    for name in paths:
        parts = name.split('/')
        if len(parts) != 4 or parts[0] != 'conformers' or parts[3] != 'receipt.json':
            continue
        _, cid, step, _ = parts
        if step not in ('opt1', 'opt2'):
            continue
        folder = (run/name).parent
        log = log_for(folder, 'opt')
        geometry = orca_read(log, 'opt', xyz_path=log.with_suffix('.xyz'))['geometry']
        if step == 'opt2':
            for stage in ('sp', 'freq'):
                directory = folder.parent/stage
                if (directory/'receipt.json').relative_to(run).as_posix() not in paths:
                    require(cid not in accepted, 'Missing historical ORCA stage')
                    continue
                try:
                    orca_read(log_for(directory, stage), stage, expected_geometry=geometry)
                except science_formats.NonpositiveFrequency:
                    require(cid not in accepted and any(r['id'] == cid and r['reason'] == 'highE_imag_dropped'
                                                        for r in audit['exclusions']),
                            'Unverified historical ORCA frequency')
            checked.add(cid)
    require(accepted <= checked, 'Missing historical ORCA optimization')


class CandidateResult(NamedTuple):
    candidate: str
    state: Path
    conformers_sha256: str


def complete_candidate(run, identity):
    manifest = digest(run/'conformers.json')
    save(run/'state.json', {'identity': identity, 'status': 'complete',
                            'conformers_sha256': manifest})
    return CandidateResult(run.name, run/'state.json', manifest)


class RejectedOptimization(ValueError):
    """An optimization finished and its unusable output has a verified receipt."""


def reject_optimization(receipt, log, signature, exc, *, normal_termination, **artifacts):
    require(normal_termination in log.read_text(errors='replace'),
            'Unfinished {}stage {}; archive it before retrying'.format(
                'ORCA ' if normal_termination.startswith('ORCA') else '', log.parent))
    save(receipt, {'input_sha256': signature, 'output_sha256': digest(log), 'stage': 'opt',
                   'status': 'rejected_opt', 'reason': str(exc), **artifacts})
    raise RejectedOptimization(str(exc)) from exc


def verify_stage_receipt(receipt, inp, log, signature, label):
    old = json.loads(receipt.read_text(encoding='utf-8'))
    expected_inp = old.get('actual_input_sha256', signature)
    require(old['input_sha256'] == signature and inp.is_file() and digest(inp) == expected_inp
            and log.is_file() and digest(log) == old['output_sha256'],
            'Changed {}input/output in {}; choose a new run directory'.format(label, log.parent))
    return old


GAUSSIAN_SCF_FALLBACKS = (
    'SCF=(XQC,MaxCycle=256)',
    'SCF=(XQC,MaxCycle=256,Conver=7)',
)


def orca_input(cfg, geom=None, template=None):
    return science_formats.orca_input(cfg, geom, template or _resources()/'05_tem.inp')


_ORCA_KEEP_EXTS = {'.inp', '.log', '.xyz', '.hess', '.gbw'}


def _cleanup_orca_scratch(directory):
    """Remove transient ORCA scratch files after receipt verification."""
    for item in Path(directory).iterdir():
        if not item.is_file() or item.name == 'receipt.json':
            continue
        name = item.name.lower()
        if item.suffix.lower() in _ORCA_KEEP_EXTS and '.tmp' not in name and '.tqf' not in name:
            continue
        if any(tok in name for tok in ('.tmp', '.tqf', '.densities', '.scfp', '.scfr')) or item.suffix.lower() in ('.opt', '.engrad', '.ges', '.cis'):
            try:
                item.unlink()
            except OSError:
                pass


def _orca_driver(cfg):
    """Resolve PBS wrapper names before replacing PATH or entering a stage directory."""
    name = cfg.get('software', {}).get('orca')
    require(isinstance(name, str) and name, 'Missing orca')
    driver = name if Path(name).is_absolute() else shutil.which(name)
    require(driver and Path(driver).is_absolute(), 'Missing or non-absolute orca: '+name)
    return driver


def orca_opt_freq(template, geom, cfg, directory, stage):
    directory.mkdir(parents=True, exist_ok=True)
    variant = None
    if v62_protocol.enabled(cfg) and (stage == 'opt' or (stage == 'freq' and directory.name == 'rescue_freq')):
        variant = directory.name
    text = orca_opt_freq_input(template, cfg, geom, variant=variant)
    stem = artifact_stem(directory, cfg, 'Orca', stage)
    inp, log = directory / (stem + '.inp'), directory / (stem + '.log')
    xyz_out = directory / (stem + '.xyz')
    receipt = directory / 'receipt.json'
    signature = hashlib.sha256(text.encode()).hexdigest()
    xyz_path = xyz_out if stage == 'opt' else None
    if receipt.exists():
        old = verify_stage_receipt(receipt, inp, log, signature, 'ORCA ')
        if stage == 'opt' and 'xyz_sha256' in old:
            expected_xyz = old['xyz_sha256']
            require((not xyz_out.exists() if expected_xyz is None else
                     xyz_out.is_file() and digest(xyz_out) == expected_xyz),
                    'Changed ORCA optimization XYZ in {}; choose a new run directory'.format(directory))
        if stage == 'opt' and old.get('status') == 'rejected_opt':
            raise RejectedOptimization(old['reason'])
        return orca_read(log, stage, xyz_path=xyz_path, expected_geometry=geom)
    require(not log.exists(), 'Unfinished ORCA stage {}; archive it before retrying'.format(directory))
    with inp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(text)
    run_orca(cfg, inp, directory, log)
    artifacts = {'xyz_sha256': digest(xyz_out) if xyz_out.is_file() else None} if stage == 'opt' else {}
    try:
        result = orca_read(log, stage, xyz_path=xyz_path, expected_geometry=geom)
    except science_formats.UnverifiedOrcaResult:
        raise
    except ValueError as exc:
        if stage == 'opt':
            reject_optimization(receipt, log, signature, exc, normal_termination='ORCA TERMINATED NORMALLY',
                                **artifacts)
        if stage == 'freq' and isinstance(exc, science_formats.NonpositiveFrequency):
            save(receipt, {'input_sha256': signature, 'output_sha256': digest(log), 'stage': stage, 'status': 'rejected_frequency'})
        raise
    save(receipt, {'input_sha256': signature, 'output_sha256': digest(log), 'stage': stage,
                   'opt_solvation': cfg.get('opt_solvation', 'none'),
                   'solvent': cfg.get('solvent', 'chloroform') if cfg.get('opt_solvation', 'none') == 'cpcm' else None,
                   **artifacts})
    _cleanup_orca_scratch(directory)
    return result



def orca_ecd(template_path, geom, cfg, directory):
    from module_options import ecd_orca_text, options
    directory.mkdir(parents=True, exist_ok=True)
    text = ecd_orca_text(Path(template_path).read_text(encoding='utf-8'), cfg, geom)
    stem = artifact_stem(directory, cfg, 'Orca', directory.name)
    inp, log = directory/(stem+'.inp'), directory/(stem+'.log')
    receipt = directory/'receipt.json'
    signature = hashlib.sha256(text.encode('utf-8')).hexdigest()
    expected_states = options(cfg)['ecd_states']
    if receipt.exists():
        verify_stage_receipt(receipt, inp, log, signature, 'ORCA ECD ')
        result = orca_ecd_read(log)
        require(rms(geom, result['geometry']) < 1e-4, 'ORCA ECD geometry changed')
        require(len(result['transitions']) == expected_states, 'Incomplete/unexpected ORCA ECD state count')
        return result
    if log.exists():
        require(False, 'Unfinished ORCA ECD stage {}; archive it before retrying'.format(directory))
    inp.write_bytes(text.encode('utf-8'))
    run_orca(cfg, inp, directory, log)
    result = orca_ecd_read(log)
    require(rms(geom, result['geometry']) < 1e-4, 'ORCA ECD geometry changed')
    require(len(result['transitions']) == expected_states, 'Incomplete/unexpected ORCA ECD state count')
    save(receipt, {
        'input_sha256': signature,
        'output_sha256': digest(log),
        'stage': 'ecd',
        'engine': 'orca',
        'ecd_states': expected_states,
    })
    _cleanup_orca_scratch(directory)
    return result



def orca_sp(geom, cfg, directory):
    directory.mkdir(parents=True, exist_ok=True)
    text = orca_input(cfg,geom)
    stem = artifact_stem(directory, cfg, 'Orca', 'sp')
    inp, log = directory/(stem+'.inp'), directory/(stem+'.log')
    receipt = directory/'receipt.json'
    signature = hashlib.sha256(text.encode()).hexdigest()
    cached = receipt.is_file()
    if cached:
        old = json.loads(receipt.read_text())
        require(old['input_sha256'] == signature and old['output_sha256'] == digest(log)
                and inp.is_file() and digest(inp)==signature, 'ORCA stage changed')
    else:
        require(not log.exists(), 'Unfinished ORCA stage {}; archive before retry'.format(directory))
        with inp.open('w',encoding='utf-8',newline='\n') as stream:stream.write(text)
        run_orca(cfg, inp, directory, log)
    energy = orca_read(log, 'sp', expected_geometry=geom)['energy']
    from solvent_options import metadata
    solvation = metadata(cfg)
    if v62_protocol.enabled(cfg):
        solvation = dict(model='SMD', solvent=cfg['solvent'])
    if not cached:
        save(receipt, {'input_sha256': signature, 'output_sha256': digest(log),'solvation':solvation})
        _cleanup_orca_scratch(directory)
    return energy


def populations(records, cfg, directory, previous=None):
    directory.mkdir(parents=True, exist_ok=True)
    sher = cfg['shermo']
    settings = shermo_settings(cfg, _resources()/'shermo_settings.ini')
    settings_path = directory/'settings.ini'
    old_settings_match = settings_path.is_file() and settings_path.read_text() == settings
    if not old_settings_match:
        settings_path.write_text(settings)
    legacy = {row['id']: row for row in (previous or {}).get('records', [])}
    # Run individually: explicit ID-to-energy mapping, never parse sorted percentages.
    for row in records:
        name = 'Shermo_weight_{}_{}'.format(directory.parent.name,row['id'].upper()) if cfg.get('output_layout')=='direct_v1' else row['id']
        log = directory/(name+'.log')
        receipt = log.with_suffix('.receipt.json')
        argv = [cfg['software']['shermo'], row['frequency'], '-E', str(row['sp_energy'])]
        inputs = {'frequency_sha256': digest(row['frequency']), 'sp_energy': row['sp_energy'],
                  'settings_sha256': digest(settings_path)}
        if receipt.is_file():
            saved = json.loads(receipt.read_text(encoding='utf-8'))
            require(log.is_file() and saved == dict(inputs, output_sha256=digest(log)),
                    'Changed Shermo input/output in '+str(log))
            energy = shermo_gibbs(log)
        else:
            prior = legacy.get(row['id'], {})
            if (old_settings_match and log.is_file() and prior.get('shermo_log') == str(log)
                    and all(prior.get(key) == row[key] for key in ('sp_energy', 'frequency'))):
                energy = shermo_gibbs(log)
                require(energy == prior.get('gibbs_hartree'), 'Changed Shermo Gibbs energy in '+str(log))
            else:
                command(argv, directory, log)
                energy = shermo_gibbs(log)
            save(receipt, dict(inputs, output_sha256=digest(log)))
        row['gibbs_hartree'] = energy
        row['shermo_log'] = str(log)
    low = min(r['gibbs_hartree'] for r in records)
    factors = [math.exp(-(r['gibbs_hartree']-low)*627.509474/(.00198720425864083*sher['T'])) for r in records]
    total = sum(factors)
    for row, factor in zip(records, factors):
        row['weight'] = factor/total
    return sorted(records, key=lambda r: r['gibbs_hartree'])


def deduplicate_optimized(opt_rows, cfg, dedup, previous):
    dedup.mkdir(exist_ok=True)
    opt_xyz = dedup/'optimized.xyz'
    receipt = dedup/'receipt.json'
    payload = ''.join(xyz_text(row['geometry'], str(row['opt_energy'])) for row in opt_rows)
    inputs_match = opt_xyz.is_file() and opt_xyz.read_text(encoding='utf-8') == payload
    if receipt.is_file():
        saved = json.loads(receipt.read_text(encoding='utf-8'))
        require(re.fullmatch(r'cluster_[A-Za-z0-9_-]+', saved['directory']), 'Invalid DFT cluster directory')
        cluster = dedup/saved['directory']/'cluster.xyz'
        require(inputs_match and digest(opt_xyz) == saved['input_sha256'] and cluster.is_file()
                and digest(cluster) == saved['output_sha256'], 'Changed DFT cluster input/output in '+str(dedup))
    else:
        require(not (dedup/'cluster.xyz').exists() or previous is not None, 'Incomplete clustering stage')
        # Completed historical runs may have identical results from multiple retries.
        legacy = sorted(dedup.glob('cluster_*/cluster.xyz')) if previous is not None and inputs_match else []
        if legacy and len({digest(path) for path in legacy}) == 1:
            cluster = legacy[0]
        else:
            if not inputs_match:
                opt_xyz.write_text(payload, encoding='utf-8')
            cluster_dir = Path(tempfile.mkdtemp(prefix='cluster_',dir=str(dedup)))
            command([_resources()/'isostat', opt_xyz, *cluster_options(cfg,'DFT'),
                     '-nt', cfg['cores']], cluster_dir, cluster_dir/'isostat.log')
            cluster = cluster_dir/'cluster.xyz'
    kept, matched = [], set()
    for _, geom in xyz_read(cluster):
        distance, cid, row = min((rms(geom, r['geometry']), r['id'], r) for r in opt_rows)
        require(distance < 1e-4 and cid not in matched, 'Cannot uniquely map DFT cluster to parent ID')
        matched.add(cid)
        kept.append(row)
    if not receipt.is_file():
        save(receipt, {'directory': cluster.parent.name, 'input_sha256': digest(opt_xyz),
                       'output_sha256': digest(cluster)})
    return kept, matched


def run_candidate(candidate, cfg, run, config_dir=None):
    from sampling import (_load_rdkit_ref_mol, filter_rdkit_chemistry, filter_stereochemistry,
                          reference_metadata, sample, sdf_reference, _rdkit_chemistry_split)
    from module_options import options
    modules=options(cfg)
    source = Path(candidate['input']).resolve()
    require(source.exists(), 'Missing input '+str(source))
    runtime = science_runtime.current()
    runtime.begin(candidate, cfg, run, config_dir)
    pinned = runtime.ensemble
    validate_input_structure(source, cfg)
    try:
        run.mkdir(parents=True, exist_ok=runtime.resume)
    except FileExistsError as exc:
        raise ValueError('Candidate output already exists: '+str(run)) from exc
    state = run/'state.json'
    identity = {'config': calculation_config(cfg), 'candidate': candidate, 'input_sha256': digest(source),
                'resources_sha256': {p.name:digest(p) for p in _resources().iterdir() if p.is_file()}}
    sdf = sdf_reference(source)
    if sdf is not None and sdf != source:
        identity['sdf_sha256'] = digest(sdf)
    if pinned:
        require(identity['input_sha256'] == hashlib.sha256(pinned[0]).hexdigest()
                and identity.get('sdf_sha256') == hashlib.sha256(pinned[1]).hexdigest(),
                'Changed frozen XYZ or SDF')
    saved = previous = None
    if state.exists():
        saved = json.loads(state.read_text(encoding='utf-8'))
        old = saved['identity']
        old_config = old.get('config', {})
        require({k: v for k, v in old.items() if k != 'config'} ==
                {k: v for k, v in identity.items() if k != 'config'} and
                (calculation_config(old_config) == identity['config'] or
                 is_additive_config_extension(old_config, identity['config'])),
                'Run configuration changed; use new run_id')
        manifest = run/'conformers.json'
        if (saved.get('conformers_sha256') is not None or saved.get('status') == 'complete') and manifest.is_file():
            previous_hash = digest(manifest)
            matches = saved.get('conformers_sha256', previous_hash) == previous_hash
            require(matches or saved.get('status') != 'complete', 'Changed conformer manifest in '+str(run))
            if matches:
                previous = json.loads(manifest.read_text(encoding='utf-8'))
    running = {'identity': identity, 'status': 'running'}
    if previous is not None:
        running['conformers_sha256'] = previous_hash
    if v62_protocol.enabled(cfg):
        from v62_dft_funnel import run_pipeline
        v62_protocol.validate(cfg)
        runtime.check_sampling(source, cfg, run/'sampling')
        if saved is not None and saved.get('status') == 'complete':
            require(previous is not None and candidate_complete(run, identity, for_reuse=True),
                    'Invalid V6.2 evidence')
            return CandidateResult(run.name, state, previous_hash)
        save(state, running)
        run_pipeline(cfg, candidate, run, _resources(), opt_freq=orca_opt_freq, sp=orca_sp,
                     populations=populations, rejected_opt=RejectedOptimization)
        return complete_candidate(run, identity)
    save(state, running)
    direct_xyz = source.suffix.lower() == '.xyz'
    sampling_dir = run/'sampling'
    ensemble = source if direct_xyz else sample(source, cfg, sampling_dir)
    blocks = xyz_blocks(pinned[0].decode()) if pinned else xyz_read(ensemble)
    validate_electrons([a[0] for a in blocks[0][1]], cfg)
    ref_info = None
    if direct_xyz:
        if pinned:
            from sampling import xyz_reference
            ref_info = xyz_reference(pinned[1], sdf, blocks[0][1], cfg['charge'])
        else:
            ref_info = _load_rdkit_ref_mol(source, sampling_dir/'molecule.mol2', blocks[0][1], cfg['charge'])
        if ref_info is not None and ref_info['authoritative']:
            _, rejected = _rdkit_chemistry_split(blocks, ref_info)
            require(not rejected, 'Direct XYZ ensemble differs from authoritative SDF: '+str(rejected))
        sampling_dir.mkdir(exist_ok=True)
        save(sampling_dir/'sampling.json', {'protocol': 'external_xyz', 'atom_reference': str(source),
             'input_frame_count': len(blocks), 'input_energy_model': cfg.get('input_energy_model'),
             'reference_graph': reference_metadata(ref_info, source),
             'rdkit_topology_filter': ref_info is not None})
        save(sampling_dir/'atom_map.json', [
            {'input_serial': i, 'calculation_atom': i, 'element': atom[0]}
            for i, atom in enumerate(blocks[0][1], 1)])
    if quick_conformers(modules):
        from conformer_exports import electronic_records
        require(source.suffix.lower()!='.xyz' or cfg.get('input_energy_model')=='gfn2',
                'Fast XYZ input requires explicit input_energy_model=gfn2; arbitrary energies cannot be labelled GFN2')
        rows=electronic_records(blocks,cfg['shermo']['T'])
        save(run/'conformers.json',{'candidate':candidate['id'],'config':cfg,'ensemble_total':len(blocks),
             'dft_selected':0,'coverage_within_computed_ensemble':1.0,'records':rows,'nmr_ids':[],
             'exclusions':[],'weight_model':'gfn2_electronic_energy'})
        return complete_candidate(run, identity)
    stereo_path = run/'sampling/stereocenters.json'
    stereo = json.loads(stereo_path.read_text(encoding='utf-8')) if stereo_path.is_file() else []
    limit = cfg['max_conformers']
    require(limit == 0 or limit > 0, 'Invalid conformer cap')
    selected = select_ensemble(blocks, limit, cfg.get('gfn2_energy_window_kcal'))
    validate_electrons([a[0] for a in selected[0][2]], cfg)
    if not direct_xyz:
        mol2_path = sampling_dir/'molecule.mol2'
        ref_info = _load_rdkit_ref_mol(source, mol2_path, selected[0][2], cfg['charge'])
    selection_audit = {}
    if cfg.get('hbond_profile') == 'polyol':
        from polyol import stratified_selection
        require(not direct_xyz or cfg.get('input_energy_model') == 'gfn2',
                'polyol XYZ ensembles require input_energy_model=gfn2')
        pool = select_ensemble(blocks, 0, cfg['gfn2_energy_window_kcal'])
        selected, selection_audit = stratified_selection(pool, limit, ref_info['mol'] if ref_info else None, rms,
                                                         cfg.get('hbond_reserve_slots'))
        selection_audit['gfn2_window_kcal'] = cfg['gfn2_energy_window_kcal']
        if selection_audit.get('selected'):
            low = ensemble_energy(pool[0][1])
            for row, (_, comment, _) in zip(selection_audit['selected'], selected):
                row['relative_gfn2_kcal'] = (ensemble_energy(comment)-low)*627.509474
        save(sampling_dir/'hbond_selection.json', selection_audit)
    opt_engine = cfg.get('opt_engine', 'orca_b97_3c')
    opt_templates = ('03_orca_opt_tem1.inp', '03_orca_opt_tem2.inp')
    opt_rows, exclusions = [], []
    for index, comment, geom in selected:
        cid = 'c{:04d}'.format(index)
        work = run/'conformers'/cid
        work.mkdir(parents=True, exist_ok=True)
        source_name = 'Geom_source_{}_{}.xyz'.format(candidate['id'],cid.upper()) if cfg.get('output_layout')=='direct_v1' else 'source.xyz'
        (work/source_name).write_text(xyz_text(geom, comment), encoding='utf-8')
        optimized = None
        current_geom = geom
        for attempt, template_name in enumerate(opt_templates, 1):
            attempt_dir = work/('opt'+str(attempt))
            try:
                candidate_opt = orca_opt_freq(_resources()/template_name, current_geom, cfg, attempt_dir, 'opt')
            except science_formats.UnverifiedOrcaResult:
                raise
            except ValueError as exc:
                if not isinstance(exc, RejectedOptimization) and (
                        (attempt_dir/'receipt.json').exists() or 'Unfinished ORCA stage' in str(exc)
                        or 'Unfinished stage' in str(exc)):
                    raise
                exclusions.append({'id': cid, 'attempt': attempt, 'reason': str(exc)})
                # Carry forward last available coordinates on restart when compatible.
                if opt_engine in ORCA_OPT_ENGINES:
                    xyz_fallback = attempt_dir/(artifact_stem(attempt_dir, cfg, 'Orca', 'opt')+'.xyz')
                    if xyz_fallback.is_file():
                        try:
                            next_geom = xyz_read(xyz_fallback)[-1][1]
                            if [a[0] for a in next_geom] == [a[0] for a in current_geom]:
                                current_geom = next_geom
                        except ValueError:
                            pass
                continue
            try:
                if ref_info is not None:
                    filter_rdkit_chemistry([('', candidate_opt['geometry'])], ref_info)
                elif stereo:
                    filter_stereochemistry([('', candidate_opt['geometry'])], stereo)
            except ValueError as exc:
                exclusions.append({'id': cid, 'attempt': attempt, 'reason': 'Post-opt stereochemistry/connectivity rejected: ' + str(exc)})
                optimized = None
                break
            optimized = candidate_opt
            break
        if optimized is None:
            exclusions.append({'id': cid, 'reason': 'All optimization attempts failed or rejected'})
            continue
        opt_rows.append({'id': cid, 'geometry': optimized['geometry'], 'opt_energy': optimized['energy']})
    require(bool(opt_rows), 'All optimization attempts failed for every selected conformer')
    kept, matched = deduplicate_optimized(opt_rows, cfg, run/'dft_dedup', previous)
    exclusions += [{'id': r['id'], 'reason': 'DFT isostat duplicate/threshold exclusion'} for r in opt_rows if r['id'] not in matched]
    sp_before_freq = bool(cfg.get('sp_before_freq', False))
    sp_window = cfg.get('sp_freq_window_kcal') if sp_before_freq else None
    anchor_sp = None
    sp_exclusions = []
    if sp_before_freq:
        for row in kept:
            work = run/'conformers'/row['id']
            row['sp_energy'] = orca_sp(row['geometry'], cfg, work/'sp')
        if sp_window is not None:
            sp_window = float(sp_window)
            kept.sort(key=lambda row: row['sp_energy'])
    records = []
    for row in kept:
        if anchor_sp is not None:
            rel_sp = (row['sp_energy'] - anchor_sp) * 627.509474
            if rel_sp > sp_window + 1e-12:
                exclusions.append({'id': row['id'], 'delta_sp_kcal': rel_sp,
                                   'reason': 'SP energy window exclusion (ΔE_SP = {:.2f} kcal/mol > {:.2f})'.format(rel_sp, sp_window)})
                sp_exclusions.append({'id': row['id'], 'delta_sp_kcal': rel_sp})
                continue
        work = run/'conformers'/row['id']
        try:
            freq = orca_opt_freq(_resources()/'04_orca_freq_tem.inp', row['geometry'], cfg, work/'freq', 'freq')
        except ValueError as exc:
            if 'imaginary/zero frequencies' not in str(exc):
                raise
            exclusions.append({'id': row['id'], 'reason': str(exc)})
            continue
        freq_dir = work/'freq'
        freq_sw = 'Orca'
        row.update(frequency=str(freq_dir/(artifact_stem(freq_dir,cfg,freq_sw,'freq')+'.log')), geometry=freq['geometry'])
        if not sp_before_freq:
            row['sp_energy'] = orca_sp(row['geometry'], cfg, work/'sp')
        if sp_window is not None and anchor_sp is None:
            anchor_sp = row['sp_energy']
        records.append(row)
    require(bool(records), 'No frequency-qualified conformers')
    if selection_audit:
        selection_audit['sp_frequency_gate'] = {
            'window_kcal': sp_window, 'anchor': records[0]['id'], 'anchor_sp_hartree': anchor_sp,
            'sp_count': len(kept), 'frequency_attempted': len(kept)-len(sp_exclusions),
            'excluded_before_frequency': sp_exclusions,
        }
        save(sampling_dir/'hbond_selection.json', selection_audit)
    records = populations(records, cfg, run/'shermo', previous)
    low_g = records[0]['gibbs_hartree']
    min_w = cfg.get('nmr_min_weight')
    g_win = cfg.get('nmr_energy_window_kcal')
    chosen = [records[0]]
    covered = records[0]['weight']
    for row in records[1:]:
        rel_g = (row['gibbs_hartree'] - low_g) * 627.509474
        if covered >= cfg['population_coverage']:
            exclusions.append({'id': row['id'], 'reason': 'Excluded from NMR by cumulative coverage ({:.4f} >= {})'.format(covered, cfg['population_coverage'])})
            continue
        if g_win is not None and rel_g > float(g_win) + 1e-12:
            exclusions.append({'id': row['id'], 'reason': 'Excluded from NMR by ΔG window ({:.2f} > {:.2f} kcal/mol)'.format(rel_g, float(g_win))})
            continue
        if min_w is not None and row['weight'] < float(min_w):
            exclusions.append({'id': row['id'], 'reason': 'Excluded from NMR by min weight ({:.2f}% < {:.2f}%)'.format(row['weight']*100, float(min_w)*100)})
            continue
        chosen.append(row)
        covered += row['weight']
    for row in chosen:
        row['nmr_weight'] = row['weight']/covered
        row['nmr'] = {}
        for method in cfg['methods']:
            directory = run/'conformers'/row['id']/('nmr'+method)
            row['nmr'][method] = orca7.run(directory,cfg,method,row['geometry'])
        if modules['coupling']:
            directory = run/'conformers'/row['id']/'coupling'
            row['coupling']={'coupling':orca7.run(directory,cfg,'JHH_fast',row['geometry'])}
        if modules['ecd']:
            row['ecd']={}
            for method in modules['ecd_methods']:
                directory=run/'conformers'/row['id']/('ecd'+method)
                orca_ecd(_resources()/('07_orca_tem'+method+'_ecd.inp'),row['geometry'],cfg,directory)
                row['ecd'][method]=str(directory/(artifact_stem(directory,cfg,'Orca',directory.name)+'.log'))
    save(run/'conformers.json', {'candidate': candidate['id'], 'config': cfg, 'ensemble_total': len(blocks),
         'dft_selected': len(selected), 'coverage_within_computed_ensemble': covered,
         'target_population_coverage': cfg['population_coverage'], 'actual_nmr_coverage': covered,
         'coverage_shortfall': covered < cfg['population_coverage'] - 1e-9,
         'records': records, 'nmr_ids': [r['id'] for r in chosen], 'exclusions': exclusions,
         'weight_model':'orca_shermo_free_energy',
         **({'hbond_selection': selection_audit} if selection_audit else {})})
    return complete_candidate(run, identity)


UNSUPPORTED_ELEMENTS = {
    'I': '碘（I）不在支持范围：内置 6-31G/6-311G 模板不覆盖 I，缺少自旋–轨道屏蔽修正，'
         'DP4+/STS 标度也未针对该类体系验证。请去掉碘，或改用专门的处理方案。',
}


def input_elements(path):
    """Explicit element symbols from one input geometry."""
    return input_structure(Path(path))[0]


def input_structure(path):
    suffix = path.suffix.lower()
    formal_charge, missing_h = None, False
    if suffix == '.xyz':
        elements = [a[0] for a in xyz_read(path)[0][1]]
    elif suffix == '.pdb':
        atoms = [line for line in path.read_text(encoding='utf-8-sig').splitlines()
                 if line.startswith(('ATOM  ', 'HETATM'))]
        elements = [line[76:78].strip().title() for line in atoms]
        charges = [line[78:80].strip() for line in atoms if line[78:80].strip()]
        if charges and all(re.fullmatch(r'[1-9][+-]', c) for c in charges):
            formal_charge = sum(int(c[0]) * (1 if c[1] == '+' else -1) for c in charges)
    elif suffix in ('.sdf', '.mol', '.mol2'):
        text = path.read_text(encoding='utf-8-sig').split('$$$$', 1)[0]
        try:
            from rdkit import Chem
        except ImportError:
            mol = None
        else:
            reader = Chem.MolFromMol2Block if suffix == '.mol2' else Chem.MolFromMolBlock
            mol = reader(text, sanitize=False, removeHs=False)
            if mol is not None:
                formal_charge = Chem.GetFormalCharge(mol)
                if Chem.SanitizeMol(mol, catchErrors=True) == Chem.SanitizeFlags.SANITIZE_NONE:
                    missing_h = any(a.GetNumImplicitHs() or a.GetNumExplicitHs() for a in mol.GetAtoms())
        if mol is not None:
            elements = [a.GetSymbol() for a in mol.GetAtoms()]
        elif suffix == '.mol2':
            block = text.partition('@<TRIPOS>ATOM')[2].split('@<TRIPOS>', 1)[0]
            elements = [line.split()[5].split('.')[0].title() for line in block.splitlines()
                        if len(line.split()) >= 6]
        else:
            elements, formal_charge = molfile_atoms(text)
    else:
        elements = []
    require(elements and all(el in ELEMENTS[1:] for el in elements),
            'Cannot determine explicit input elements: '+str(path))
    return elements, formal_charge, missing_h


def molfile_atoms(text):
    """Read explicit elements and MDL formal-charge records when RDKit is unavailable."""
    lines = text.splitlines()
    if len(lines) < 4:
        return [], None
    if 'V3000' in lines[3]:
        block = text.replace('-\nM  V30 ', '').partition('BEGIN ATOM')[2].partition('END ATOM')[0]
        rows = [line.split()[2:] for line in block.splitlines() if len(line.split()) >= 8]
        return [r[1] for r in rows], sum(int(c) for c in re.findall(r'\bCHG=(-?\d+)\b', block))
    if not lines[3][:3].strip().isdigit():
        return [], None
    rows = lines[4:4+int(lines[3][:3])]
    codes = {'1': 3, '2': 2, '3': 1, '5': -1, '6': -2, '7': -3}
    charges = {i: codes.get(row[36:39].strip(), 0) for i, row in enumerate(rows, 1)}
    records = [row.split()[3:] for row in lines if row.startswith('M  CHG')]
    if records:
        charges = {int(atom): int(charge) for record in records
                   for atom, charge in zip(record[::2], record[1::2])}
    return [row[31:34].strip() for row in rows], sum(charges.values())


def validate_electrons(elements, cfg):
    electrons = sum(ELEMENTS.index(el) for el in elements) - cfg['charge']
    unpaired = cfg['multiplicity'] - 1
    require(electrons >= unpaired and (electrons-unpaired) % 2 == 0,
            'Electron count incompatible with charge/multiplicity; verify explicit hydrogen atoms')


def validate_input_structure(path, cfg):
    elements, formal_charge, missing_h = input_structure(path)
    require(formal_charge is None or formal_charge == cfg['charge'],
            '{}: input formal charge {} conflicts with configured charge {}'.format(path, formal_charge, cfg['charge']))
    require(not missing_h, str(path)+': include all hydrogen atoms explicitly before sampling')
    validate_electrons(elements, cfg)
    return elements


def validate_config(cfg):
    return project_options.validate_config(cfg, root=ROOT)


def module_preflight(cfg, config_dir, modules):
    """Fail closed on missing inputs of the optional quality-control modules."""
    from module_options import analysis
    settings = analysis(cfg)
    if modules['spectra']:
        require(calibration_profiles.profile_path(cfg,ROOT).is_file(), 'Missing ORCA7 profiles')
        from module_options import spectrum_methods
        spectrum_methods(settings['spectrum_method'], cfg['methods'])
        for name in [item.strip() for item in str(settings.get('anmr_files') or '').split(',') if item.strip()]:
            trace = Path(name)
            if not trace.is_absolute():
                trace = Path(config_dir)/trace
            require(trace.is_file(), 'Missing ANMR trace: '+str(trace))
            require(Path(name).suffix.lower() in ('.dat', '.txt', '.csv', '.out'),
                    'ANMR trace must be a text table: '+str(name))
    if modules['ann_pra']:
        from ann_pra import load_network, load_standards, network_path, standards_path
        network = network_path(cfg, config_dir)
        source = settings['annpra_reference_source']
        if source == 'network':
            require(load_network(network).get('references'),
                    'ANN-PRA reference source network needs a network with references')
        if source == 'standards':
            require(load_standards(standards_path(cfg, config_dir)) is not None,
                    'ANN-PRA reference source standards needs a standards file')
        if settings['annpra_level'] == 'nmr':
            require(settings['annpra_method'] in cfg['methods'], 'ANN-PRA method is not enabled')
        annpra_nmr.checked(cfg)
        require(annpra_nmr.NUMBER in cfg['methods'],
                'ANN-PRA computes the fourth NMR set (method 04); cfg[methods] does not list it')
        require((ROOT/annpra_nmr.TEMPLATE).is_file(), 'Missing module template 09_annpra_nmr.gjf')
        annpra_nmr.reference()
        if settings['annpra_requires_network']:
            require(network.is_file(), 'ANN-PRA strict mode needs the network weights: '+str(network))
        elif not network.is_file():
            print('ANN-PRA: no network weights at '+str(network)+'; the run will write the input table '
                  'and the transparent residual gate only (set annpra_requires_network=true to fail instead)',
                  flush=True)


def check_requirements(cfg, modules, *, project_report=False):
    """Check the frozen job environment without starting any external tools."""
    from sampling import sdf_reference

    inputs = [Path(c['input']) for c in cfg['candidates']]
    if v62_protocol.enabled(cfg):
        from v62_proxy import preflight, reference
        preflight(cfg)
        for source in inputs:
            reference(source)
    needed = requirements(modules,
                          sampling=any(p.suffix.lower() != '.xyz' for p in inputs),
                          project_report=project_report,
                          authoritative=any(sdf_reference(p) is not None for p in inputs))
    for name in needed['tools']:
        if name == 'isostat':
            path = ROOT/'resources'/'isostat'
        elif name == 'orca':
            path = _orca_driver(cfg)
        else:
            path = cfg.get('software', {}).get(name)
            require(isinstance(path, str) and path, 'Missing {}: {}'.format(name, path))
            if name == 'openmpi':
                require(Path(path).is_absolute(), 'Expected absolute openmpi root: '+path)
                path = Path(path)/'bin'/('mpirun.exe' if os.name == 'nt' else 'mpirun')
            elif not Path(path).is_absolute():
                path = shutil.which(path)
        require(path and Path(path).is_file(), 'Missing {}: {}'.format(name, path))
        require(os.access(path, os.X_OK), 'Software not executable: {} ({})'.format(name, path))
    for name in needed['packages']:
        try:
            import_module(name)
            if name == 'rdkit':
                import_module('rdkit.Chem.rdFMCS' if needed['alignment'] else 'rdkit.Chem')
        except (ImportError, OSError) as exc:
            raise ValueError('Cannot import {}: {}'.format(name, exc)) from exc
    for filename in needed['templates']:
        require((ROOT/'resources'/filename).is_file(), 'Missing workflow resource '+filename)


def main(*, entry=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check','run','post','unlock'])
    parser.add_argument('config')
    parser.add_argument('--candidate', help='run or unlock a single candidate ID')
    parser.add_argument('--candidates', help='run: comma- or colon-separated candidate subset (skips postprocessing)')
    parser.add_argument('--force', action='store_true',
                        help='unlock: release the gate even when its owner still looks alive')
    parser.add_argument('--calibration', choices=calibration_profiles.PROFILES)
    args = parser.parse_args()
    config_path = Path(args.config).resolve()
    if args.action != 'check':
        require_pbs_project(config_path.parent)
        require(entry is not None, "Run the installed workflow CLI for this operation")
    cfg = json.loads(config_path.read_text(encoding='utf-8'))
    if args.calibration:
        cfg['calibration'] = args.calibration
    for c in cfg['candidates']:
        c['input'] = str((config_path.parent/c['input']).resolve())
    cfg['output'] = str((config_path.parent/cfg['output']).resolve())
    if cfg.get('output_layout')=='direct_v1':
        require(cfg['output']==str(config_path.parent/'过程文件') and not (config_path.parent/'过程文件').is_symlink(),
                'Direct layout requires a real project/过程文件 directory')
    if args.action == 'unlock':
        return entry(args, config_path, cfg, [], False)
    validate_config(cfg)
    require(not (args.candidate and args.candidates), '--candidate and --candidates are mutually exclusive')
    batch = [item.strip() for item in re.split(r'[,:]', args.candidates or '') if item.strip()]
    if len(set(batch)) != len(batch):
        raise ValueError('Duplicate candidate ID in --candidates: ' + str(args.candidates))
    known = [c['id'] for c in cfg['candidates']]
    if args.candidate is not None:
        require(args.action == 'run', '--candidate is only valid with run')
        require(any(c['id'] == args.candidate for c in cfg['candidates']), 'Unknown candidate ID: ' + str(args.candidate))
    if batch:
        require(args.action == 'run', '--candidates is only valid with run')
        unknown = [cid for cid in batch if cid not in known]
        require(not unknown, 'Unknown candidate ID(s): ' + ','.join(unknown))
    project_report = config_path.name == 'job.json' and (config_path.parent/'project.ini').is_file()
    if args.action == 'check':
        from module_options import options
        modules=options(cfg)
        check_requirements(cfg, modules, project_report=project_report)
        module_preflight(cfg, config_path.parent, modules)
        for c in cfg['candidates']:
            require(Path(c['input']).exists(), 'Missing input '+c['input'])
            elems = validate_input_structure(Path(c['input']), cfg)
            for element in elems:
                require(element not in UNSUPPORTED_ELEMENTS,
                        UNSUPPORTED_ELEMENTS.get(element, 'Unsupported element '+element))
            heavy_halogens = sorted(set(elems) & {'Br', 'Cl'})
            if heavy_halogens:
                print('[HALA WARNING] Candidate {}: contains halogen(s) {}; non-relativistic DFT NMR ignores spin-orbit HALA shielding on alpha-C (often +5~+30 ppm for C-Br). Inspect STS C-Br/C-Cl corrections and DP4+ sensitivity.'.format(
                    c['id'], ','.join(heavy_halogens)), flush=True)
            if c['input'].lower().endswith('.xyz'):
                blocks=xyz_read(c['input'])
                if quick_conformers(modules) or cfg.get('hbond_profile') == 'polyol':
                    require(cfg.get('input_energy_model')=='gfn2','Fast or polyol XYZ input requires explicit input_energy_model=gfn2')
                    for comment,_ in blocks:ensemble_energy(comment)
                select_ensemble(blocks, cfg['max_conformers'], cfg.get('gfn2_energy_window_kcal'))
            elif cfg.get('sampling_solvation', 'alpb') == 'alpb':
                from solvent_options import crest_alpb_solvent
                crest_alpb_solvent(cfg)
        print('Configuration and input checks passed; no computation submitted')
        return
    return entry(args, config_path, cfg, batch, project_report)


def execute(action, cfg, output, config_dir, candidate_id=None, candidate_ids=None, *,
            project_post=False, _scope=None):
    """Run the authorized slice in input order. The caller owns locks and publication."""
    if _scope is None:
        require_pbs_project(config_dir)
        raise ValueError("Computations require a verified PBS allocation or managed worker")
    require(action == "run" and not (candidate_id and candidate_ids), "Invalid compute request")
    selection = [candidate_id] if candidate_id else list(candidate_ids or ())
    targets = [c for c in cfg["candidates"] if not selection or c["id"] in selection]
    require(targets and (not selection or len(targets) == len(selection)), "Wrong candidate batch")
    results = []
    for candidate in targets:
        with _scope(candidate):
            results.append(run_candidate(candidate, cfg, output / candidate["id"], config_dir))
    return tuple(results)


def _export_results(cfg, output, config_dir, *, run_dp5=False, score_dp5=None):
    from module_options import options
    modules = options(cfg)
    if modules['base']=='nmr':
        from postprocess import export
        export(cfg, output, config_dir, run_dp5=run_dp5, score_dp5=score_dp5)
    from conformer_exports import export_all
    export_all(cfg,output)
    if modules['coupling']:
        from coupling import export_all as export_coupling
        export_coupling(cfg,output,config_dir)
    if modules['ann_pra']:
        from ann_pra import export_all as export_ann_pra
        export_ann_pra(cfg,output,config_dir)
    if modules['spectra']:
        from spectrum import export_all as export_spectrum
        export_spectrum(cfg,output,config_dir)
    if modules['ecd']:
        from ecd import export_all as export_ecd
        export_ecd(cfg,output,config_dir)
    if modules['noe']:
        from noe import export_all as export_noe
        export_noe(cfg, output, config_dir)


if __name__ == '__main__':
    from workflow_cli import launch
    launch()
