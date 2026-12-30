#!/usr/bin/env python3
"""Stage-isolated AutoConfoNMR workflow. Python 3.12; numpy required."""
import argparse
import csv
import errno
import hashlib
from importlib import import_module
import json
import calibration_profiles
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
import tempfile
import uuid
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from typing import Callable, NamedTuple
import annpra_nmr
from pbs_qstat import JobState, classify_job, read_job_record, valid_job_id
from protocol_options import cluster_options, coupling_mode, method_map, validate_choices
from task_requirements import quick_conformers, requirements
import orca7

ROOT = Path(__file__).resolve().parent
ELEMENTS = ('X H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn '
            'Fe Co Ni Cu Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd '
            'In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu '
            'Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn').split()
NUMBER = r'[-+]?\d+(?:\.\d*)?(?:[DEde][-+]?\d+)?'
CH2_PAIRING_MODES = ('shift_rank', 'strict_assigned', 'min_mae_legacy')
CH2_SHIFT_CONFIDENCE_PPM = 0.20


def select_primary_method(methods):
    """Pick NMR_acc as the common numbering/audit method when present, else the first sorted method."""
    ordered = sorted(str(m) for m in methods)
    if not ordered:
        raise ValueError('No NMR methods available')
    return 'NMR_acc' if 'NMR_acc' in ordered else ordered[0]


def parse_locked_ch2_carbons(spec):
    """Parse locked CH2 reference carbon labels (e.g. 'C3, C7' or ['C3', 7]) into sorted 1-based ints."""
    if spec is None or spec == '':
        return set()
    if isinstance(spec, str):
        tokens = [tok for tok in re.split(r'[,\s;，；]+', spec.strip()) if tok]
    elif isinstance(spec, (list, tuple, set)):
        tokens = list(spec)
    else:
        raise ValueError('locked_ch2_sites must be a string or list of carbon labels like C3')
    carbons = set()
    for raw in tokens:
        if isinstance(raw, bool):
            raise ValueError('locked_ch2_sites entries cannot be booleans')
        if isinstance(raw, int):
            idx = raw
        elif isinstance(raw, str):
            text = raw.strip().upper()
            match = re.fullmatch(r'C?([1-9][0-9]*)', text)
            if not match:
                raise ValueError(f'Invalid locked_ch2_sites token: {raw!r}; expected C<id> or <id>')
            idx = int(match.group(1))
        else:
            raise ValueError(f'Invalid locked_ch2_sites token: {raw!r}')
        if idx < 1:
            raise ValueError(f'locked_ch2_sites carbon index must be >= 1: {raw!r}')
        carbons.add(idx)
    return carbons


def format_locked_ch2_sites(spec):
    """Normalize locked CH2 site spec into canonical ['C3', ...] list."""
    return [f'C{idx}' for idx in sorted(parse_locked_ch2_carbons(spec))]


def resolve_ch2_pairing(cfg):
    """Resolve effective CH2 pairing mode with backward compatibility for legacy auto_swap_diastereotopic."""
    mode = cfg.get('ch2_pairing')
    if mode is not None:
        return str(mode).strip().lower()
    if bool(cfg.get('auto_swap_diastereotopic', False)):
        return 'min_mae_legacy'
    return 'shift_rank'


def is_truthy_ch2_lock(value):
    """Validate and interpret optional assignments.csv ch2_lock cell values."""
    text = str(value or '').strip().lower()
    if text in ('', 'false', '0', 'no'):
        return False
    if text in ('true', '1', 'yes', 'locked'):
        return True
    raise ValueError(f'ch2_lock 列只允许留空或 true/false/1/0/yes/no/locked，当前为 {value!r}')


def require(ok, message):
    if not ok:
        raise ValueError(message)


class _LocalCandidate(NamedTuple):
    project: Path
    candidate: str
    config: dict
    event: Callable
    verify_tool: Callable
    ensemble: tuple | None = None


class _ManagedFailure(RuntimeError):
    """Keep authorization and storage failures out of scientific fallbacks."""


# Only the host worker enters this scope after consuming its permit. Neither
# configuration fields nor environment variables can establish the scope.
_local = ContextVar('local_candidate', default=None)


def _resources():
    local = _local.get()
    return (local.project/'workflow' if local else ROOT)/'resources'


def _local_sampling(source, cfg, work):
    local = _local.get()
    if not local or cfg is not local.config or local.ensemble is not None:
        return False
    target = next(c for c in cfg['candidates'] if c['id'] == local.candidate)
    return (source == Path(target['input']) and
            work == local.project/'过程文件'/local.candidate/'sampling')


def _local_report(kind, *, argv, **details):
    local = _local.get()
    try:
        if kind == 'started':
            local.verify_tool(argv[0])
        local.event(kind, argv=argv, **details)
    except Exception as exc:
        raise _ManagedFailure('Cannot confirm managed software event') from exc


def _process_alive(pid):
    if os.name=='nt':
        # os.kill(pid,0) is NOT a probe on Windows: signal 0 is CTRL_C_EVENT and
        # GenerateConsoleCtrlEvent(0,pid) broadcasts Ctrl+C to that process group,
        # which kills the caller's own console session.
        import ctypes
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        handle=kernel.OpenProcess(0x1000,False,int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            error=ctypes.get_last_error()
            if error in (87,1168):   # ERROR_INVALID_PARAMETER / ERROR_NOT_FOUND
                return False
            return True if error==5 else None  # ERROR_ACCESS_DENIED: exists
        try:
            code=ctypes.c_uint()
            if not kernel.GetExitCodeProcess(handle,ctypes.byref(code)):
                return None
            return code.value==259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid,0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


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


def _pbs_job_state(pbs_job_id):
    """'running' / 'finished' for a reliable reply, None for an inconclusive query.

    A crashed PBS job leaves its atomic gate behind, and the next submission would
    be refused forever. Only a definite scheduler answer unblocks the project;
    "cannot connect" must never be read as "job finished".
    """
    if not valid_job_id(pbs_job_id):
        return None
    qstat = shutil.which('qstat')
    if not qstat:
        fallback = Path('/opt/gridview/pbs/dispatcher/bin/qstat')
        if fallback.is_file() and os.access(fallback, os.X_OK):
            qstat = str(fallback)
    if not qstat:
        return None
    job_str = str(pbs_job_id)
    env = os.environ.copy()
    if '.' in job_str and 'PBS_SERVER' not in env:
        env['PBS_SERVER'] = job_str.split('.', 1)[1].split('.', 1)[0]
    try:
        from pbs_qstat import query_job
        state, _ = query_job(job_str, run=subprocess.run, executable=qstat, env=env)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if state in (JobState.TERMINAL, JobState.MISSING):
        return 'finished'
    return 'running' if state == JobState.ACTIVE else None


def _guard_owner(path):
    try:
        owner=read_job_record(Path(path))
    except (OSError,ValueError,RecursionError):
        return None
    name = Path(path).parent.name
    return owner if isinstance(owner,dict) and owner.get('guard_name', name) == name else None


def guard_is_stale(owner):
    """True only when the recorded owner is provably gone.

    Unreadable owners stay authoritative: an unscheduled process may still be
    writing its record, so the gate is released only by evidence.
    """
    if (not isinstance(owner, dict) or type(owner.get('pid')) is not int
            or not 0 < owner['pid'] <= 2**31 - 1
            or any(not isinstance(owner.get(k), str) or not owner[k].strip()
                   or owner[k].strip() != owner[k] for k in ('host', 'token'))
            or (owner.get('pbs_job_id') is not None and not valid_job_id(owner['pbs_job_id']))):
        return False
    if owner.get('host')==socket.gethostname():
        return _process_alive(owner['pid']) is False
    return _pbs_job_state(owner.get('pbs_job_id'))=='finished'


def reclaim_stale_guard(guard):
    """Remove a provably abandoned gate atomically. Returns the stale owner record or None."""
    owner=_guard_owner(guard/'owner.json')
    if not guard_is_stale(owner):
        return None
    token = owner.get('token', '')
    claim = guard.parent/('.workflow.reclaim_'+hashlib.sha256(f'{guard.name}:{token}'.encode()).hexdigest())
    try:
        claim.mkdir()
    except FileExistsError:
        return None
    stale_tmp = guard.parent / (guard.name + '.stale_' + uuid.uuid4().hex)
    try:
        if _guard_owner(guard/'owner.json') != owner:
            return None
        guard.rename(stale_tmp)
    except (FileNotFoundError, OSError):
        return None
    finally:
        claim.rmdir()
    shutil.rmtree(stale_tmp, ignore_errors=True)
    return owner


class GateBusy(ValueError):
    """A gate is already held. Retrying acquisition never retries the protected work."""


@contextmanager
def output_lock(output, guard_name='.workflow.guard', *, reclaim=True):
    """One atomic shared gate on every node; kernel locks provide an extra check."""
    output.mkdir(parents=True, exist_ok=True)
    guard=output/guard_name
    try:
        guard.mkdir()
    except FileExistsError as exc:
        # A dead PID cannot establish that an entire managed unit exited.
        if _local.get():
            raise ValueError('Managed candidate guard already exists: '+str(guard)) from exc
        if not reclaim:
            raise GateBusy('Existing workflow guard: '+str(guard)) from exc
        stale=reclaim_stale_guard(guard)
        if stale is None:
            raise GateBusy('Another workflow/postprocessor is using '+str(output)+'; inspect '
                             +str(guard/'owner.json')+' (a gate left by a crashed run can be removed '
                             'with: nmrflow.py unlock <job.json>)') from exc
        print('Workflow gate left by crashed run reclaimed: '+str(stale),file=sys.stderr)
        try:
            guard.mkdir()
        except FileExistsError as retry_exc:
            raise GateBusy('Another workflow/postprocessor is using '+str(output)+'; inspect '
                             +str(guard/'owner.json')) from retry_exc
    owner_path=guard/'owner.json'
    owner={'token':uuid.uuid4().hex,'pid':os.getpid(),'host':socket.gethostname(),
           'guard_name':guard_name,
           'pbs_job_id':os.environ.get('PBS_JOBID'),'started':time.strftime('%Y-%m-%d %H:%M:%S'),
           'mechanism':'atomic_directory_and_kernel','kernel_lock_errno':None}
    try:
        save(owner_path,owner)
        lock_file = output/(guard_name+'.lock' if guard_name != '.workflow.guard' else '.workflow.lock')
        if not reclaim and os.path.lexists(lock_file):
            from runtime_files import _checked
            require(_checked(lock_file, directory=False).st_nlink == 1, 'Linked workflow lock')
        # Managed first attempts never reuse a lock inode or follow an old link.
        with lock_file.open('x+b' if _local.get() else 'a+b') as handle:
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                if os.fstat(handle.fileno()).st_size == 0:
                    handle.write(b'0');handle.flush()
                handle.seek(0)
                lock,unlock=lambda:msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1),lambda:msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                lock,unlock=lambda:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB),lambda:fcntl.flock(handle,fcntl.LOCK_UN)
            acquired=False
            try:
                try:
                    lock();acquired=True
                except OSError as exc:
                    if os.name!='nt' and exc.errno in (errno.ENOLCK,errno.ENOSYS,errno.EOPNOTSUPP):
                        # All V2 clients still hold the SAME atomic-directory gate.
                        # Never fall back to a separate per-node/local lock.
                        owner.update(mechanism='atomic_directory',kernel_lock_errno=exc.errno)
                        save(owner_path,owner)
                    elif exc.errno in (errno.EACCES,errno.EAGAIN):
                        raise ValueError('Another workflow/postprocessor is using '+str(output)) from exc
                    else:
                        raise ValueError('Workflow lock service failed for '+str(output)+': '+str(exc)) from exc
                yield handle
            finally:
                if acquired:
                    handle.seek(0)  # msvcrt unlocks relative to the current offset.
                    unlock()
    finally:
        if owner_path.is_file():
            require(json.loads(owner_path.read_text(encoding='utf-8'))['token']==owner['token'],'Workflow gate ownership changed; retained '+str(guard))
            owner_path.unlink()
        guard.rmdir()


def unlock_project(output, force=False, guard_name='.workflow.guard'):
    """Release a workflow gate by hand when the scheduler cannot prove it stale."""
    guard=Path(output)/guard_name
    if not guard.exists():
        print('No workflow gate to release: '+str(guard))
        return
    if not force:
        # Use the same evidence, atomic claim and ownership recheck as automatic recovery.
        if not guard.is_dir() or reclaim_stale_guard(guard) is None:
            raise ValueError('Workflow gate is still owned or ownership is unclear: ' + str(guard)
                             + '; rerun with --force only after confirming that run is gone')
    elif guard.is_dir():
        shutil.rmtree(guard)
    else:
        guard.unlink()
    print('Released workflow gate: '+str(guard))


@contextmanager
def candidate_locks(output, candidate_ids, *, reclaim=True):
    with ExitStack() as locks:
        handles = {}
        for cid in sorted(candidate_ids):
            require(re.fullmatch(r'[A-Za-z0-9_-]+', cid) is not None, 'Invalid candidate ID: '+cid)
            handles[cid] = locks.enter_context(output_lock(
                output, guard_name='.workflow.guard_cand_'+cid, reclaim=reclaim))
        yield handles


@contextmanager
def _project_post_guard(output, candidates, *, reclaim=True):
    with output_lock(output, guard_name='.workflow.guard_post', reclaim=reclaim):
        incomplete = [c['id'] for c in candidates if not candidate_complete(output/c['id'])]
        require(not incomplete, 'All candidates must be complete before postprocessing. 计算未完成或产物校验失败：'
                + ', '.join(incomplete))
        yield


@contextmanager
def postprocess_lock(output, candidates, *, reclaim=True):
    with candidate_locks(output, [candidate['id'] for candidate in candidates], reclaim=reclaim) as handles:
        with _project_post_guard(output, candidates, reclaim=reclaim):
            yield handles


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def calculation_config(cfg):
    from module_options import options
    result = base_calculation_config(cfg)
    modules = options(cfg)
    modules.pop('spectra')  # Plotting uses existing shieldings.
    modules.pop('noe')  # Distances use existing geometries and populations.
    modules.pop('dp5')  # Report-time score uses existing method 02 artifacts.
    if not modules['ecd']:
        for key in ('ecd_engine', 'ecd_methods', 'ecd_states', 'ecd_solvent'):
            modules.pop(key)
    else:
        modules['ecd_methods'] = sorted(set(modules['ecd_methods']))
    result['modules'] = modules
    result['methods'] = sorted(set(cfg.get('methods', []))) if modules['base'] == 'nmr' else []
    return result


def base_calculation_config(cfg):
    """Fields shared by the conformer foundation and all spectroscopy stages."""
    return {key: value for key, value in cfg.items()
            if key not in ('methods', 'modules', 'task_preset', 'nmr_methods',
                           'postprocessing', 'experiment', 'assignments', 'module_analysis',
                           'allow_cross_class_candidates', 'auto_swap_diastereotopic',
                           'ch2_pairing', 'locked_ch2_sites',
                           'calibration', 'exclude_exchangeable_h', 'auto_assign_unassigned')}


def is_additive_config_extension(old_cfg, new_cfg):
    from module_options import options
    old, new = options(old_cfg), options(new_cfg)
    if (base_calculation_config(old_cfg) != base_calculation_config(new_cfg)
            or old['conformer_weight'] != 'free_energy' or new['conformer_weight'] != 'free_energy'
            or (old['base'] != new['base'] and (old['base'], new['base']) != ('conformers', 'nmr'))):
        return False
    old_methods = set(calculation_config(old_cfg)['methods'])
    new_methods = set(calculation_config(new_cfg)['methods'])
    switches = ('ann_pra', 'coupling', 'ecd')
    if not old_methods <= new_methods or any(old[key] and not new[key] for key in switches):
        return False
    ecd_extended = False
    if old['ecd']:
        old_ecd, new_ecd = set(old['ecd_methods']), set(new['ecd_methods'])
        if not old_ecd <= new_ecd or any(old[key] != new[key] for key in ('ecd_engine', 'ecd_states', 'ecd_solvent')):
            return False
        ecd_extended = old_ecd < new_ecd
    return (old['base'] != new['base'] or old_methods < new_methods or ecd_extended
            or any(new[key] and not old[key] for key in switches))


def manifest_matches_config(manifest, cfg):
    return calculation_config(manifest['config']) == calculation_config(cfg)


def resolve_calculation_paths(cfg, directory):
    directory = Path(directory)
    return dict(cfg, output=str((directory/cfg['output']).resolve()),
                candidates=[dict(c, input=str((directory/c['input']).resolve())) for c in cfg['candidates']])


def save(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    from project_views import publish_directory
    publish_directory(tmp, path, replace=True)


def candidate_complete(run, expected_identity=None):
    manifest = run/'conformers.json'
    try:
        state = json.loads((run/'state.json').read_text(encoding='utf-8'))
        if not (isinstance(state, dict) and state.get('status') == 'complete' and manifest.is_file()
                and ('conformers_sha256' not in state or state['conformers_sha256'] == digest(manifest))):
            return False
        if expected_identity is None:
            return True
        identity = state.get('identity', {})
        return all((calculation_config(identity[key]) == calculation_config(value) if key == 'config'
                    else identity[key] == value) for key, value in expected_identity.items())
    except (KeyError, OSError, TypeError, ValueError):
        return False


def complete_candidate(run, identity):
    save(run/'state.json', {'identity': identity, 'status': 'complete',
                            'conformers_sha256': digest(run/'conformers.json')})


def xyz_read(path):
    return xyz_blocks(Path(path).read_text(encoding='utf-8'))


def xyz_blocks(text):
    """Parse the same ordered XYZ records during planning and execution."""
    lines = text.splitlines()
    result = []
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        n = int(lines[i])
        require(n > 1 and i+n+2 <= len(lines), 'Invalid/truncated XYZ')
        geom = []
        for line in lines[i+2:i+n+2]:
            p = line.split()
            require(len(p) == 4 and p[0] in ELEMENTS[1:], 'Invalid XYZ atom')
            xyz = [float(x) for x in p[1:]]
            require(all(math.isfinite(x) for x in xyz), 'Nonfinite coordinate')
            geom.append([p[0]] + xyz)
        result.append((lines[i+1], geom))
        i += n+2
    require(bool(result), 'Empty XYZ')
    symbols = [x[0] for x in result[0][1]]
    require(all([x[0] for x in g] == symbols for _, g in result), 'Atom order differs across XYZ blocks')
    return result


def xyz_text(geom, comment=''):
    return '{}\n{}\n{}\n'.format(len(geom), comment, '\n'.join(
        '{} {:.10f} {:.10f} {:.10f}'.format(*x) for x in geom))


def ensemble_energy(comment):
    """Read CREST's Hartree-first or isostat's explicitly labelled comment."""
    labelled = re.fullmatch(r'\s*Energy\s*=\s*('+NUMBER+r')\s+(?:a\.u\.|Eh|Hartree)'
                            r'(?:\s+#Cluster:\s*\d+)?\s*',comment,re.I)
    if labelled:
        value = labelled[1]
    else:
        require(not re.search(r'\b(?:kcal|kJ|eV)\b',comment,re.I),
                'Ensemble energy must be in Hartree, not another unit')
        tokens = comment.split()
        require(tokens and re.fullmatch(NUMBER,tokens[0]),
                'Unsupported ensemble energy comment; expected Hartree-first CREST or Energy = ... a.u. isostat format')
        value = tokens[0]
    energy = float(value.replace('D','E').replace('d','e'))
    require(math.isfinite(energy),'Nonfinite ensemble energy')
    return energy


def select_ensemble(blocks, limit, energy_window_kcal=None):
    indexed = [(i,c,g) for i,(c,g) in enumerate(blocks,1)]
    if energy_window_kcal is not None and indexed:
        energies = {i:ensemble_energy(c) for i,c,_ in indexed}
        indexed.sort(key=lambda r:(energies[r[0]],r[0]))
        low = energies[indexed[0][0]]
        indexed = [r for r in indexed if (energies[r[0]]-low)*627.509474 <= energy_window_kcal + 1e-12]
        if limit and len(indexed) > limit:
            indexed = indexed[:limit]
        return indexed
    if limit and len(indexed) > limit:
        energies = {i:ensemble_energy(c) for i,c,_ in indexed}
        indexed.sort(key=lambda r:(energies[r[0]],r[0]))
        indexed = indexed[:limit]
    return indexed


def geometry_text(geom):
    return '\n'.join('{} {:.10f} {:.10f} {:.10f}'.format(*a) for a in geom)


def gaussian_read(path, stage):
    text = Path(path).read_text(errors='replace')
    require('Normal termination of Gaussian' in text and 'Error termination' not in text,
            '{}: Gaussian did not terminate normally'.format(path))
    energies = re.findall(r'SCF Done:.*?=\s*(' + NUMBER + ')', text)
    require(bool(energies), '{}: missing SCF energy'.format(path))
    orientations = re.findall(r'(?:Standard|Input) orientation:\s*\n\s*-+\n.*?\n\s*-+\n(.*?)\n\s*-+', text, re.S)
    require(bool(orientations), '{}: missing atomic geometry'.format(path))
    geom = []
    for row in orientations[-1].splitlines():
        p = row.split()
        require(len(p) == 6 and 0 < int(p[1]) < len(ELEMENTS), 'Unsupported orientation table')
        geom.append([ELEMENTS[int(p[1])]] + [float(v) for v in p[3:6]])
    frequencies = [float(x.replace('D', 'E')) for row in re.findall(r'Frequencies --\s*([^\n]+)', text)
                   for x in row.split()]
    if stage == 'opt':
        require('Optimization completed.' in text or
                'Optimization completed on the basis of negligible forces.' in text,
                '{}: optimization not converged'.format(path))
    if stage == 'freq':
        require(bool(frequencies), '{}: no frequencies'.format(path))
        require(len(frequencies) in (3*len(geom)-6,3*len(geom)-5), '{}: incomplete frequency list'.format(path))
        require(all(math.isfinite(v) for v in frequencies), 'Nonfinite frequency')
        require(min(frequencies) > 0, '{}: imaginary/zero frequencies {}'.format(path, min(frequencies)))
    shielding = {}
    for a, el, val in re.findall(r'^\s*(\d+)\s+([A-Z][a-z]?)\s+Isotropic\s*=\s*(' + NUMBER + ')', text, re.M):
        idx = int(a)
        require(idx not in shielding, '{}: multiple shielding tables; split Link1 jobs first'.format(path))
        shielding[idx] = (el, float(val.replace('D', 'E')))
    if stage in ('nmr','annpra_nmr','coupling_shielding'):
        require(len(shielding) == len(geom), '{}: incomplete shielding table'.format(path))
        require(all(shielding[i+1][0] == a[0] for i, a in enumerate(geom)), 'Shielding atom identity mismatch')
    require(all(math.isfinite(x) for a in geom for x in a[1:]), 'Invalid Gaussian geometry')
    require(all(math.isfinite(v) for _,v in shielding.values()), 'Nonfinite shielding')
    require(math.isfinite(float(energies[-1].replace('D','E'))), 'Nonfinite SCF energy')
    result={'geometry': geom, 'energy': float(energies[-1].replace('D', 'E')),
            'frequencies': frequencies, 'shielding': shielding}
    if stage in ('coupling','coupling_du4'):
        from coupling import parse_fc
        result['fc_hz']=parse_fc(text,len(geom))
    if stage=='ecd':
        from ecd import parse_transitions
        result['transitions']=parse_transitions(text)
    return result


def _orca_last_cartesian(text):
    blocks = re.findall(
        r'CARTESIAN COORDINATES \(ANGSTROEM\)\s*\n\s*-+\s*\n(.*?)(?:\n\s*\n|\n\s*-{4,}|\Z)',
        text, re.S)
    require(bool(blocks), 'ORCA log missing atomic geometry')
    geom = []
    for row in blocks[-1].splitlines():
        p = row.split()
        if not p:
            continue
        require(len(p) == 4 and p[0] in ELEMENTS[1:], 'Unsupported ORCA coordinate row: ' + row)
        coords = [float(v) for v in p[1:]]
        require(all(math.isfinite(v) for v in coords), 'Nonfinite ORCA coordinate')
        geom.append([p[0]] + coords)
    require(bool(geom), 'Empty ORCA geometry block')
    return geom


def _orca_frequencies(text, natoms):
    pos = text.rfind('VIBRATIONAL FREQUENCIES')
    require(pos != -1, 'ORCA freq log missing VIBRATIONAL FREQUENCIES')
    all_modes = []
    started = False
    for line in text[pos:].splitlines()[1:]:
        match = re.match(r'^\s*(\d+):\s+([-+]?\d+(?:\.\d+)?)\s+cm\*\*-1', line)
        if match:
            started = True
            all_modes.append((int(match.group(1)), float(match.group(2))))
        elif started and (line.strip().startswith('NORMAL MODES') or line.strip().startswith('----')):
            break
    require(len(all_modes) == 3 * natoms, 'Incomplete ORCA frequency mode count')
    # Strip the 5 (linear) or 6 (nonlinear) translational/rotational zero modes.
    zero_count = 0
    for idx, val in all_modes[:6]:
        if abs(val) < 1e-6:
            zero_count += 1
        else:
            break
    vib = [val for idx, val in all_modes[zero_count:]]
    require(len(vib) in (3 * natoms - 6, 3 * natoms - 5), 'Unexpected ORCA vibrational mode count')
    require(all(math.isfinite(v) for v in vib), 'Nonfinite ORCA frequency')
    return vib


def orca_read(path, stage, xyz_path=None):
    text = Path(path).read_text(errors='replace')
    require(re.search(r'Program Version\s+7\.0\.0\b',text), 'ORCA 7.0.0 required')
    require('ORCA TERMINATED NORMALLY' in text and 'aborting the run' not in text.lower(),
            '{}: ORCA did not terminate normally'.format(path))
    energies = re.findall(r'FINAL SINGLE POINT ENERGY\s+(' + NUMBER + ')', text)
    require(bool(energies), '{}: missing ORCA SCF energy'.format(path))
    energy = float(energies[-1].replace('D', 'E').replace('d', 'e'))
    require(math.isfinite(energy), 'Nonfinite ORCA energy')
    if stage == 'opt':
        require('THE OPTIMIZATION HAS CONVERGED' in text, '{}: ORCA optimization not converged'.format(path))
    if xyz_path is not None and Path(xyz_path).is_file():
        geom = xyz_read(xyz_path)[-1][1]
    else:
        geom = _orca_last_cartesian(text)
    frequencies = []
    if stage == 'freq':
        frequencies = _orca_frequencies(text, len(geom))
        if min(frequencies) <= 0:
            raise ValueError('{}: imaginary/zero frequencies {}'.format(path, min(frequencies)))
    return {'geometry': geom, 'energy': energy, 'frequencies': frequencies, 'shielding': {}}


def rms(a, b):
    import numpy as np
    require([x[0] for x in a] == [x[0] for x in b], 'Atom identity/order mismatch')
    p, q = np.array([x[1:] for x in a],dtype=float), np.array([x[1:] for x in b],dtype=float)
    p -= p.mean(axis=0)
    q -= q.mean(axis=0)
    u, _, vt = np.linalg.svd(p.T @ q)
    correction = np.eye(3)
    correction[-1, -1] = np.linalg.det(u @ vt)
    return float(np.sqrt(((p @ (u @ correction @ vt) - q)**2).sum()/len(a)))


def command(argv, cwd, log, env=None, stdin=None):
    cwd = Path(cwd)
    cwd.mkdir(parents=True, exist_ok=True)
    stream = os.environ.get('NMR_STREAM_LOG') == '1'
    detail = stream and (env if env is not None else os.environ).get('NMR_DETAIL_LOG', '1') != '0'
    project = os.environ.get('NMR_PROJECT_DIR')

    def report(kind, **details):
        local = _local.get()
        if local or project:
            details.update(argv=[str(a) for a in argv], cwd=str(cwd), log=str(log))
            if local:
                _local_report(kind, **details)
            else:
                from project_views import event, refresh_from_env
                event(project, kind, **details)
                refresh_from_env()

    if stream:
        print('\n=== 软件开始 {} | {} ===\n工作目录：{}\n独立日志：{}'.format(
            time.strftime('%Y-%m-%d %H:%M:%S'), ' '.join(str(a) for a in argv), cwd, log), flush=True)
    with Path(log).open('wb') as out:
        report('started')
        if detail:
            # A temporary input file avoids pipe deadlocks for interactive batch menus.
            with tempfile.TemporaryFile() as inp:
                if stdin is not None:
                    inp.write(stdin.encode()); inp.seek(0)
                with subprocess.Popen([str(a) for a in argv],cwd=str(cwd),env=env,stdin=inp,
                                      stdout=subprocess.PIPE,stderr=subprocess.STDOUT) as process:
                    while True:
                        chunk = process.stdout.read1(65536)
                        if not chunk:
                            break
                        out.write(chunk); out.flush()
                        if hasattr(sys.stdout,'buffer'):
                            sys.stdout.buffer.write(chunk); sys.stdout.buffer.flush()
                        else:
                            sys.stdout.write(chunk.decode('utf-8',errors='replace')); sys.stdout.flush()
                    code = process.wait()
        else:
            result = subprocess.run([str(a) for a in argv], cwd=str(cwd), env=env,
                                    input=stdin.encode() if stdin is not None else None,
                                    stdout=out, stderr=subprocess.STDOUT)
            code = result.returncode
    report('finished', returncode=code)
    if stream:
        print('\n=== 软件结束 {} | 返回值 {} | {} ==='.format(time.strftime('%Y-%m-%d %H:%M:%S'),code,log),flush=True)
    require(code == 0, 'Command failed ({}); see {}'.format(code, log))


def artifact_stem(directory, cfg, software, stage):
    """Human-readable filenames for new projects; frozen legacy names stay valid."""
    directory = Path(directory)
    if cfg.get('output_layout') != 'direct_v1' or not re.fullmatch(r'c\d+', directory.parent.name):
        return 'job'
    candidate, conformer = directory.parents[2].name, directory.parent.name.upper()
    require(re.fullmatch(r'[A-Za-z0-9_-]+',candidate), 'Invalid candidate artifact name')
    if stage == 'opt':
        attempt = re.fullmatch(r'opt([123])', directory.name)
        require(attempt, 'Missing optimization attempt number')
        return '{}_opt_{}_{}_A{:02d}'.format(software,candidate,conformer,int(attempt[1]))
    phase = directory.name if stage in ('nmr','ecd') else stage
    return '{}_{}_{}_{}'.format(software,phase,candidate,conformer)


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
    from solvent_options import orca_text
    text = orca_text(Path(template or _resources()/'05_tem.inp').read_text(encoding='utf-8'),cfg)
    text = re.sub(r'%maxcore\s+\d+', '%maxcore {}'.format(cfg['orca_maxcore_mb']), text, flags=re.I)
    text = re.sub(r'nprocs\s+\d+', 'nprocs {}'.format(cfg['cores']), text, flags=re.I)
    text = re.sub(r'\* xyz\s+0\s+1', '* xyz {} {}'.format(cfg['charge'], cfg['multiplicity']), text)
    if geom is not None:
        text = text.replace('[GEOMETRY]', geometry_text(geom))
    return text


ORCA_OPT_ENGINES = {
    'orca_b97_3c': 'B97-3c',
    'orca_r2scan_svp': 'r2SCAN def2-SVP def2/J D4',
    'orca_r2scan3c': 'r2SCAN-3c',
}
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


def orca_opt_freq_input(template, cfg, geom=None):
    from solvent_options import orca_text
    text = Path(template).read_text(encoding='utf-8').replace('\r\n', '\n')
    engine = cfg.get('opt_engine', 'orca_r2scan3c')
    routes = re.findall(r'(?m)^![^\n]*', text)
    require(len(routes) == 1, 'ORCA template should contain one simple input line')
    method_line = routes[0]
    if engine in ORCA_OPT_ENGINES and ORCA_OPT_ENGINES[engine] != 'r2SCAN-3c':
        method_line = method_line.replace('r2SCAN-3c', ORCA_OPT_ENGINES[engine], 1)
    if method_line != routes[0]:
        text = text.replace(routes[0], method_line, 1)
    opt_model = {'model': 'CPCM'} if cfg.get('opt_solvation', 'none') == 'cpcm' else None
    text = orca_text(text, dict(cfg, orca_solvation=opt_model))
    text = re.sub(r'%maxcore\s+\d+', '%maxcore {}'.format(cfg['orca_maxcore_mb']), text, flags=re.I)
    text = re.sub(r'nprocs\s+\d+', 'nprocs {}'.format(cfg['cores']), text, flags=re.I)
    text = re.sub(r'\* xyz\s+0\s+1', '* xyz {} {}'.format(cfg['charge'], cfg['multiplicity']), text)
    if geom is not None:
        text = text.replace('[GEOMETRY]', geometry_text(geom))
    return text


def _orca_driver(cfg):
    """Resolve PBS wrapper names before replacing PATH or entering a stage directory."""
    name = cfg.get('software', {}).get('orca')
    require(isinstance(name, str) and name, 'Missing orca')
    driver = name if Path(name).is_absolute() else shutil.which(name)
    require(driver and Path(driver).is_absolute(), 'Missing or non-absolute orca: '+name)
    return driver


def run_orca(cfg, inp, directory, log):
    driver = _orca_driver(cfg)
    if _local.get():
        # Host-only dependency. Ordinary PBS runtime snapshots omit site probes.
        env = import_module('site_probes').orca_environment(cfg['software'])
        return command([driver, inp.name], directory, log, env=env)
    env = os.environ.copy()
    env['NMR_DETAIL_LOG'] = '0'
    mpi = cfg['software']['openmpi']
    orca_dir = str(Path(driver).parent)
    env['PATH'] = mpi + '/bin:' + orca_dir + ':/usr/bin:/bin'
    env['LD_LIBRARY_PATH'] = mpi + '/lib:' + orca_dir + ':' + env.get('LD_LIBRARY_PATH', '')
    env.update(OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1', OMPI_MCA_btl='self,vader,tcp')
    command([driver, inp.name], directory, log, env=env)


def orca_opt_freq(template, geom, cfg, directory, stage):
    directory.mkdir(parents=True, exist_ok=True)
    text = orca_opt_freq_input(template, cfg, geom)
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
        return orca_read(log, stage, xyz_path=xyz_path)
    require(not log.exists(), 'Unfinished ORCA stage {}; archive it before retrying'.format(directory))
    with inp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(text)
    run_orca(cfg, inp, directory, log)
    artifacts = {'xyz_sha256': digest(xyz_out) if xyz_out.is_file() else None} if stage == 'opt' else {}
    try:
        result = orca_read(log, stage, xyz_path=xyz_path)
        if stage == 'opt':
            require(rms(geom, result['geometry']) < 100, 'ORCA optimization geometry changed excessively')
    except ValueError as exc:
        if stage == 'opt':
            reject_optimization(receipt, log, signature, exc, normal_termination='ORCA TERMINATED NORMALLY',
                                **artifacts)
        if stage == 'freq' and 'imaginary/zero frequencies' in str(exc):
            save(receipt, {'input_sha256': signature, 'output_sha256': digest(log), 'stage': stage, 'status': 'rejected_frequency'})
        raise
    if stage == 'freq':
        require(rms(geom, result['geometry']) < 1e-4, 'ORCA freq geometry changed')
    save(receipt, {'input_sha256': signature, 'output_sha256': digest(log), 'stage': stage,
                   'opt_solvation': cfg.get('opt_solvation', 'none'),
                   'solvent': cfg.get('solvent', 'chloroform') if cfg.get('opt_solvation', 'none') == 'cpcm' else None,
                   **artifacts})
    _cleanup_orca_scratch(directory)
    return result



def orca_ecd_read(log_path):
    from ecd import parse_orca_transitions
    text = Path(log_path).read_text(encoding='utf-8', errors='replace')
    geom = _orca_last_cartesian(text)
    transitions = parse_orca_transitions(text)
    return {'geometry': geom, 'transitions': transitions}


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
    output = log.read_text(errors='replace')
    values = re.findall(r'FINAL SINGLE POINT ENERGY\s+('+NUMBER+')', output)
    require('ORCA TERMINATED NORMALLY' in output and len(values) == 1, 'ORCA output invalid')
    energy = float(values[0])
    require(math.isfinite(energy), 'Invalid ORCA energy')
    from solvent_options import metadata
    if not cached:
        save(receipt, {'input_sha256': signature, 'output_sha256': digest(log),'solvation':metadata(cfg)})
        _cleanup_orca_scratch(directory)
    return energy


def shermo_gibbs(log):
    matches = re.findall(r'Sum of electronic energy and thermal correction to G:\s*('+NUMBER+')', log.read_text())
    require(len(matches) == 1, 'Expected one Shermo Gibbs energy: '+str(log))
    energy = float(matches[0].replace('D','E').replace('d','e'))
    require(math.isfinite(energy), 'Nonfinite Shermo Gibbs energy')
    return energy


def shermo_settings(cfg, template):
    """Render the same Shermo input for a preview and a live weight calculation."""
    sher = cfg['shermo']
    settings = Path(template).read_text()
    allowed = {'T','P','ilowfreq','intpvib','ravib','sclZPE','sclheat','sclS','sclCV','conc','imode','defmass'}
    for key, val in sher.items():
        require(key in allowed, 'Unsupported Shermo setting: '+key)
        require('\n' not in str(val) and '\r' not in str(val), 'Invalid Shermo setting value')
        pattern = r'(?m)^[ \t]*'+re.escape(key)+r'[ \t]*=.*$'
        line = key+'= '+str(val)
        if re.search(pattern, settings):
            settings = re.sub(pattern, lambda _: line, settings)
        else:
            settings = line+'\n'+settings
    return settings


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
    local = _local.get()
    pinned = local.ensemble if local else None
    if pinned:
        require(source == local.project/'inputs'/(local.candidate+'.xyz'), 'Different XYZ location')
    validate_input_structure(source, cfg)
    try:
        run.mkdir(parents=True, exist_ok=_local.get() is None)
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
    previous = None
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
        complete_candidate(run, identity)
        return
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
    complete_candidate(run, identity)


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


def validate_optimization(cfg):
    opt_engine = cfg.get('opt_engine', 'orca_b97_3c')
    require(opt_engine in ORCA_OPT_ENGINES,'V5 requires an ORCA optimization engine')
    if cfg['methods']:
        require(opt_engine=='orca_b97_3c' and (cfg.get('opt_solvation','none')=='none' or cfg.get('hbond_profile')=='polyol'),
                'V5 STX150 requires gas B97-3c geometry')
    opt_solvation = cfg.get('opt_solvation', 'none')
    require(opt_solvation in ('none', 'cpcm'), 'opt_solvation must be none or cpcm')



def validate_config(cfg):
    from polyol import validate as validate_polyol
    validate_polyol(cfg)
    from module_options import validate
    validate(cfg)
    require(cfg.get('output_layout') in (None,'direct_v1'), 'Unknown output layout')
    require(all(isinstance(cfg[k],int) and not isinstance(cfg[k],bool)
                for k in ['charge','multiplicity','cores','memory_gb','orca_maxcore_mb','max_conformers']),
            'Charge, multiplicity, resources and conformer cap must be integers')
    require(cfg['cores'] > 0 and cfg['memory_gb'] > 0, 'Invalid resources')
    require(cfg['max_conformers'] >= 0 and cfg['orca_maxcore_mb'] > 0, 'Invalid conformer cap/MaxCore')
    require(cfg['orca_maxcore_mb']*cfg['cores'] < cfg['memory_gb']*1024*.85, 'ORCA MaxCore leaves insufficient memory margin')
    require(0 < cfg['population_coverage'] <= 1, 'Coverage must be (0,1]')
    require(cfg['charge'] == int(cfg['charge']) and cfg['multiplicity'] >= 1, 'Invalid charge/spin')
    from solvent_options import canonical_solvent, orca_model, crest_alpb_solvent
    canonical_solvent(cfg.get('solvent','chloroform'))
    orca_model(cfg)
    require(all(isinstance(cfg['shermo'][k],(int,float)) and not isinstance(cfg['shermo'][k],bool)
                and math.isfinite(cfg['shermo'][k]) and cfg['shermo'][k]>0 for k in ('T','P')),
            'Invalid thermochemistry state')
    require(cfg['candidates'], 'No candidates supplied')
    validate_optimization(cfg)
    from protocol_options import BUDGET_PROFILES
    budget_profile = cfg.get('budget_profile', 'custom')
    require(budget_profile in (tuple(BUDGET_PROFILES) + ('custom',)),
            'budget_profile must be one of ' + ', '.join(tuple(BUDGET_PROFILES) + ('custom',)))
    window = cfg.get('gfn2_energy_window_kcal')
    if window is not None:
        require(isinstance(window, (int, float)) and not isinstance(window, bool) and math.isfinite(window) and window > 0,
                'gfn2_energy_window_kcal must be a finite positive number or null')
    if 'sp_before_freq' in cfg:
        require(isinstance(cfg['sp_before_freq'], bool), 'sp_before_freq must be boolean')
    for pos_win in ('sp_freq_window_kcal', 'nmr_energy_window_kcal'):
        val = cfg.get(pos_win)
        if val is not None:
            require(isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val > 0,
                    pos_win + ' must be a finite positive number or null')
    if cfg.get('nmr_min_weight') is not None:
        mw = cfg['nmr_min_weight']
        require(isinstance(mw, (int, float)) and not isinstance(mw, bool) and math.isfinite(mw) and 0 <= mw < 1,
                'nmr_min_weight must be in [0, 1)')
    mode = coupling_mode(cfg)
    require(mode=='JHH_fast','Only JHH_fast is supported')
    sampling_engine = cfg.get('sampling_engine', 'crest_gff_gfn2')
    require(sampling_engine in ('crest_gff_gfn2', 'crest_gfn2_quick'),
            'sampling_engine must be crest_gff_gfn2 or crest_gfn2_quick')
    sampling_solvation = cfg.get('sampling_solvation', 'alpb')
    require(sampling_solvation in ('alpb', 'none'),
            'sampling_solvation must be alpb or none')
    if sampling_solvation == 'alpb':
        crest_alpb_solvent(cfg)
    sampling_tier = cfg.get('sampling_tier', 'auto')
    require(sampling_tier in ('auto', 'rigid', 'flexible'),
            'sampling_tier must be auto, rigid or flexible')
    if 'sampling_gfn2_max_frames' in cfg and cfg['sampling_gfn2_max_frames'] is not None:
        sgf = cfg['sampling_gfn2_max_frames']
        require(isinstance(sgf, int) and not isinstance(sgf, bool) and sgf >= 0,
                'sampling_gfn2_max_frames must be a non-negative integer')
    if 'sampling_ewin' in cfg and cfg['sampling_ewin'] is not None:
        se = cfg['sampling_ewin']
        require(isinstance(se, (int, float)) and not isinstance(se, bool) and math.isfinite(se) and se > 0,
                'sampling_ewin must be a finite positive number or null')
    if 'sampling_crest_quick' in cfg and cfg['sampling_crest_quick'] is not None:
        require(isinstance(cfg['sampling_crest_quick'], bool), 'sampling_crest_quick must be boolean or null')
    if 'sampling_auto_fallback' in cfg:
        require(isinstance(cfg['sampling_auto_fallback'], bool), 'sampling_auto_fallback must be boolean')
    if 'sampling_fallback_min_ratio' in cfg and cfg['sampling_fallback_min_ratio'] is not None:
        mr = cfg['sampling_fallback_min_ratio']
        require(isinstance(mr, (int, float)) and not isinstance(mr, bool) and math.isfinite(mr) and 0 <= mr <= 1,
                'sampling_fallback_min_ratio must be in [0, 1]')
    for flag in ('allow_cross_class_candidates', 'auto_swap_diastereotopic', 'exclude_exchangeable_h',
                 'auto_assign_unassigned'):
        if flag in cfg:
            require(isinstance(cfg[flag], bool), flag + ' must be boolean')
    if 'ch2_pairing' in cfg and cfg['ch2_pairing'] is not None:
        require(isinstance(cfg['ch2_pairing'], str) and cfg['ch2_pairing'].strip().lower() in CH2_PAIRING_MODES,
                'ch2_pairing must be one of ' + ', '.join(CH2_PAIRING_MODES))
    if 'locked_ch2_sites' in cfg and cfg['locked_ch2_sites'] is not None:
        parse_locked_ch2_carbons(cfg['locked_ch2_sites'])
    if 'openconf' in cfg and cfg['openconf'] is not None:
        oc = cfg['openconf']
        require(isinstance(oc, dict), 'openconf must be a mapping')
        require(isinstance(oc.get('enabled', False), bool), 'openconf.enabled must be boolean')
        from sampling import openconf_max_out
        openconf_max_out(oc)
        require(isinstance(oc.get('random_seed', 64281), int) and not isinstance(oc.get('random_seed', 64281), bool),
                'openconf.random_seed must be an integer')
        require(isinstance(oc.get('preset', 'ensemble'), str) and bool(oc.get('preset', 'ensemble').strip()),
                'openconf.preset must be a non-empty string')
    validate_choices(cfg)
    parameters = calibration_profiles.parameters(cfg, ROOT)
    branches = set()
    for branch in cfg['postprocessing']:
        kind, method = branch['kind'], branch['method']
        require(kind in ('dp4','dp4plus','sts') and method in cfg['methods'], 'Unknown/disabled postprocessing branch')
        require((kind,method) not in branches, 'Duplicate postprocessing output')
        branches.add((kind,method))
        group = {'dp4':'dp4_classic','dp4plus':'dp4','sts':'sts'}[kind]
        require(branch['parameter_key'] in parameters[group], 'Unknown calibration parameter key')
        require(isinstance(branch.get('allow_exploratory',False),bool), 'allow_exploratory must be a boolean')
    for c in cfg['candidates']:
        require(re.fullmatch(r'[A-Za-z0-9_-]+', c['id']) is not None, 'Unsafe candidate ID')
    require(len(set(c['id'] for c in cfg['candidates'])) == len(cfg['candidates']), 'Duplicate candidate ID')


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


def _managed_main(config_path, candidate_id, event, *, freeze_id):
    """Private host entry after ledger authorization, never a CLI permission."""
    from project_staging import LOCAL_RECEIPT
    from runtime_files import _read_member

    require(_local.get() is None and callable(event), 'Invalid local worker context')
    require(not any(k.startswith('PBS_') for k in os.environ), 'Unexpected PBS environment')
    require(isinstance(candidate_id, str) and re.fullmatch(r'[A-Za-z0-9_-]+', candidate_id),
            'Expected one candidate')
    project = Path(config_path).parent.resolve(strict=True)
    require(Path(config_path) == project/'job.json', 'Expected canonical local job path')
    receipt = json.loads(_read_member(project, LOCAL_RECEIPT))
    recorded = receipt.pop('freeze_id', None)
    probes = import_module('site_probes')
    require(recorded == freeze_id == probes.fingerprint(receipt) and
            receipt.get('backend') == 'local' and receipt.get('root') == str(project),
            'Different local freeze')

    # The caller checked the full installation and site. Bind the bytes used
    # here to that same approved record, without importing any project code.
    def checked(name):
        data = _read_member(project, name)
        require(hashlib.sha256(data).hexdigest() == receipt['files'].get(name),
                'Changed frozen file: '+name)
        return data

    cfg = json.loads(checked('job.json'))
    targets = [c for c in cfg['candidates'] if c['id'] == candidate_id]
    require(len(targets) == 1 and cfg['output_layout'] == 'direct_v1' and cfg['output'] == '过程文件',
            'Expected one frozen local candidate')
    source = targets[0]['input']
    pinned = None
    if source == f'inputs/{candidate_id}.xyz':
        origin = json.loads(checked('plan.json'))['source']
        require(origin['kind'] == 'verified_ensemble' and cfg.get('input_energy_model') == 'gfn2'
                and origin['sha256'] == hashlib.sha256(checked('inputs/ensemble.json')).hexdigest(),
                'Unexpected local ensemble')
        pinned = (checked(source), checked(f'inputs/{candidate_id}.sdf'))
    else:
        require(source in (f'inputs/{candidate_id}.sdf', f'inputs/{candidate_id}.pdb'),
                'Unexpected local candidate input')
        checked(source)
    if source.endswith('.pdb'):
        # sampling.sdf_reference would otherwise prefer an unapproved new sibling.
        require(not os.path.lexists((project/source).with_suffix('.sdf')), 'Unexpected SDF reference')
    checked('workflow/resources/isostat')

    def verify_tool(program):
        # Long sampling can separate entry and the next executable by hours.
        # Compare with the original record, never a reloaded project receipt.
        if Path(program) == project/'workflow/resources/isostat':
            checked('workflow/resources/isostat')
            require(os.access(program, os.X_OK), 'Frozen isostat is not executable')
            return
        tools = receipt['tools']
        names = [key for key in ('python', 'obabel', 'crest', 'orca', 'shermo')
                 if key in tools and tools[key]['path'] == program]
        require(names, 'Unrecognized managed program')
        if 'orca' in names:
            names.append('openmpi')
        if 'crest' in names and 'xtb' in tools:
            names.extend(('xtb', 'xtb_data'))
        for key in names:
            expected = tools[key]
            require(probes.file_info(expected['path']) == expected, 'Changed local tool: '+key)

    token = _local.set(_LocalCandidate(project, candidate_id, cfg, event, verify_tool, pinned))
    try:
        return main()
    except _ManagedFailure as exc:
        raise exc.__cause__ from None
    finally:
        _local.reset(token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check','run','post','unlock'])
    parser.add_argument('config')
    parser.add_argument('--candidate', help='run or unlock a single candidate ID')
    parser.add_argument('--candidates', help='run: comma- or colon-separated candidate subset (skips postprocessing)')
    parser.add_argument('--force', action='store_true',
                        help='unlock: release the gate even when its owner still looks alive')
    parser.add_argument('--calibration', choices=calibration_profiles.PROFILES)
    local = _local.get()
    args = parser.parse_args(['run', str(local.project/'job.json'), '--candidate='+local.candidate]
                             if local else None)
    config_path = Path(args.config).resolve()
    if not local and args.action != 'check':
        from project_staging import require_pbs_project
        require_pbs_project(config_path.parent)
    cfg = local.config if local else json.loads(config_path.read_text(encoding='utf-8'))
    if args.calibration:
        cfg['calibration'] = args.calibration
    for c in cfg['candidates']:
        c['input'] = str((config_path.parent/c['input']).resolve())
    cfg['output'] = str((config_path.parent/cfg['output']).resolve())
    if cfg.get('output_layout')=='direct_v1':
        require(cfg['output']==str(config_path.parent/'过程文件') and not (config_path.parent/'过程文件').is_symlink(),
                'Direct layout requires a real project/过程文件 directory')
    if args.action=='unlock':
        require(args.candidates is None, 'unlock accepts --candidate for a single candidate')
        output = Path(cfg['output'])
        if args.candidate is not None:
            require(re.fullmatch(r'[A-Za-z0-9_-]+', args.candidate) is not None, 'Invalid candidate ID')
            names = ['.workflow.guard_cand_'+args.candidate]
            legacy = '.workflow.guard_'+args.candidate
            # Old candidate IDs may overlap the names now used by project/new candidate guards.
            if legacy == '.workflow.guard_post' or legacy.startswith('.workflow.guard_cand_'):
                owner = _guard_owner(output/legacy/'owner.json')
                if owner and 'guard_name' not in owner:
                    names.append(legacy)
            else:
                names.append(legacy)
        else:
            names = sorted(path.name for path in output.glob('.workflow.guard*')
                           if re.fullmatch(r'\.workflow\.guard(?:_[A-Za-z0-9_-]+)?', path.name))
        errors = []
        for name in names:
            try:
                unlock_project(output, force=args.force, guard_name=name)
            except ValueError as exc:
                errors.append(str(exc))
        require(not errors, '\n'.join(errors))
        if not names:
            print('No workflow gates to release: '+str(output))
        return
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
    project = config_path.parent
    auto_post = (args.action == 'run' and not args.candidate and bool(os.environ.get('PBS_JOBID'))
                 and project_report)
    output = Path(cfg['output'])
    execute(args.action, cfg, output, project, candidate_id=args.candidate,
            candidate_ids=batch or None, project_post=auto_post)
    if auto_post:
        from project_console import automatic_post
        automatic_post(project, cfg, output)


def execute(action,cfg,output,config_dir,candidate_id=None,candidate_ids=None,*,project_post=False):
    local = _local.get()
    if local:
        require(action == 'run' and cfg is local.config and config_dir == local.project and
                output == local.project/'过程文件' and candidate_id == local.candidate and
                candidate_ids is None and not project_post, 'Different managed candidate')
    elif action == 'run':
        from project_staging import require_pbs_project
        require_pbs_project(config_dir)
        # Job data never conveys a local worker's permission.
        require(bool(os.environ.get('PBS_JOBID')), 'Computations require a PBS allocation')
        nodefile = Path(os.environ.get('PBS_NODEFILE','/nonexistent-pbs-nodefile'))
        from runtime_files import require_runtime_path
        job_id = os.environ['PBS_JOBID'].strip().casefold().rstrip('.')
        require(not re.search(r'\.(?:pbs|other|backup|wrong)\.test(?:[.@]|$)|\.invalid$', job_id)
                and not os.environ.get('SIMULATION_ID')
                and cfg.get('source') not in ('synthetic', 'simulation', 'replay'),
                'Simulation records cannot prove a PBS allocation')
        for runtime_path in (config_dir, output, nodefile):
            require_runtime_path(runtime_path)
        require(nodefile.is_file(), 'PBS_NODEFILE is required to verify the actual single-node allocation')
        slots = [line.strip() for line in nodefile.read_text().splitlines() if line.strip()]
        require(slots and len(set(slots)) == 1 and cfg['cores'] <= len(slots),
                'This workflow requires enough allocated CPU slots on one node')
        if Path('/proc/meminfo').exists():
            available = re.search(r'^MemAvailable:\s+(\d+)',Path('/proc/meminfo').read_text(),re.M)
            require(available and int(available[1]) > (cfg['memory_gb']+4)*1024*1024,
                    'Node available memory is below application memory plus safety margin')
    if action == 'run':
        selected = [candidate_id] if candidate_id else list(candidate_ids or [])
        targets = [c for c in cfg['candidates'] if c['id'] in selected] if selected else cfg['candidates']
        with candidate_locks(output, [candidate['id'] for candidate in targets]):
            for candidate in targets:
                run_candidate(candidate, cfg, output/candidate['id'], config_dir)
            if not selected and not project_post:
                with _project_post_guard(output, cfg['candidates']):
                    _export_results(cfg, output, config_dir)
        if selected:
            print('Candidate {} complete; postprocessing deferred until all candidates finish.'.format(
                ','.join(c['id'] for c in targets)), flush=True)
        return
    with postprocess_lock(output, cfg['candidates']):
        _export_results(cfg, output, config_dir, run_dp5=action == 'post')


def _export_results(cfg, output, config_dir, *, run_dp5=False):
    from module_options import options
    modules = options(cfg)
    if modules['base']=='nmr':
        from postprocess import export
        export(cfg, output, config_dir, run_dp5=run_dp5)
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
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit('STOP: '+str(exc))
