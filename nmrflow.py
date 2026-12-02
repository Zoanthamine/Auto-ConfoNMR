#!/usr/bin/env python3
"""Stage-isolated Huangjt NMR workflow. Python >=3.8; numpy required."""
import argparse
import csv
import errno
import hashlib
import json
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
from contextlib import contextmanager
import annpra_nmr
from protocol_options import cluster_options, method_map, nmr_text, template_method, validate_choices

ROOT = Path(__file__).resolve().parent
ELEMENTS = ('X H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn '
            'Fe Co Ni Cu Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd '
            'In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu '
            'Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn').split()
NUMBER = r'[-+]?\d+(?:\.\d*)?(?:[DEde][-+]?\d+)?'


def require(ok, message):
    if not ok:
        raise ValueError(message)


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


def _pbs_job_state(pbs_job_id):
    """'running' / 'finished' when the scheduler answers, None when it cannot be asked.

    A crashed PBS job leaves its atomic gate behind, and the next submission would
    be refused forever. Only a definite scheduler answer unblocks the project;
    "cannot connect" must never be read as "job finished".
    """
    if not pbs_job_id:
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
        done = subprocess.run([qstat, '-f', job_str], capture_output=True, text=True, timeout=15, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (done.stdout or '') + (done.stderr or '')
    state_match = re.search(r'job_state\s*=\s*(\w+)', text)
    if state_match:
        return 'finished' if state_match.group(1).upper() in ('C', 'F') else 'running'
    if re.search(r'Unknown Job|Invalid Job', text, re.I):
        return 'finished'
    if re.search(r'cannot connect|Connection refused|Unauthorized', text, re.I):
        return None
    return 'running' if done.returncode == 0 else None


def _guard_owner(path):
    try:
        owner=json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError,ValueError):
        return None
    return owner if isinstance(owner,dict) else None


def guard_is_stale(owner):
    """True only when the recorded owner is provably gone.

    Unreadable owners stay authoritative: an unscheduled process may still be
    writing its record, so the gate is released only by evidence.
    """
    if not owner or not isinstance(owner.get('pid'),int):
        return False
    if owner.get('host')==socket.gethostname():
        return _process_alive(owner['pid']) is False
    return _pbs_job_state(owner.get('pbs_job_id'))=='finished'


def reclaim_stale_guard(guard):
    """Remove a provably abandoned gate atomically. Returns the stale owner record or None."""
    owner=_guard_owner(guard/'owner.json')
    if not guard_is_stale(owner):
        return None
    stale_tmp = guard.parent / (guard.name + '.stale_' + uuid.uuid4().hex)
    try:
        guard.rename(stale_tmp)
    except (FileNotFoundError, OSError):
        return None
    shutil.rmtree(stale_tmp, ignore_errors=True)
    return owner


@contextmanager
def output_lock(output, guard_name='.workflow.guard'):
    """One atomic shared gate on every node; kernel locks provide an extra check."""
    output.mkdir(parents=True, exist_ok=True)
    guard=output/guard_name
    try:
        guard.mkdir()
    except FileExistsError as exc:
        stale=reclaim_stale_guard(guard)
        if stale is None:
            raise ValueError('Another workflow/postprocessor is using '+str(output)+'; inspect '
                             +str(guard/'owner.json')+' (a gate left by a crashed run can be removed '
                             'with: nmrflow.py unlock <job.json>)') from exc
        print('Workflow gate left by crashed run reclaimed: '+str(stale),file=sys.stderr)
        try:
            guard.mkdir()
        except FileExistsError as retry_exc:
            raise ValueError('Another workflow/postprocessor is using '+str(output)+'; inspect '
                             +str(guard/'owner.json')) from retry_exc
    owner_path=guard/'owner.json'
    owner={'token':uuid.uuid4().hex,'pid':os.getpid(),'host':socket.gethostname(),
           'pbs_job_id':os.environ.get('PBS_JOBID'),'started':time.strftime('%Y-%m-%d %H:%M:%S'),
           'mechanism':'atomic_directory_and_kernel','kernel_lock_errno':None}
    try:
        save(owner_path,owner)
        with (output/(guard_name+'.lock' if guard_name != '.workflow.guard' else '.workflow.lock')).open('a+b') as handle:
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
                yield
            finally:
                if acquired:unlock()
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
    owner=_guard_owner(guard/'owner.json') if guard.is_dir() else None
    if owner and not guard_is_stale(owner) and not force:
        raise ValueError('Workflow gate is still owned by a live run: '
                         +json.dumps(owner,ensure_ascii=False)
                         +'; rerun with --force only after confirming that run is gone')
    if guard.is_dir():
        shutil.rmtree(guard)
    else:
        guard.unlink()
    print('Released workflow gate: '+str(guard))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def calculation_config(cfg):
    return {k:v for k,v in cfg.items()
            if k not in ('postprocessing','experiment','assignments','module_analysis',
                         'allow_cross_class_candidates','auto_swap_diastereotopic','exclude_exchangeable_h',
                         'auto_assign_unassigned')}


def save(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    tmp.replace(path)


def xyz_read(path):
    lines = Path(path).read_text().splitlines()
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
    if stream:
        print('\n=== 软件开始 {} | {} ===\n工作目录：{}\n独立日志：{}'.format(
            time.strftime('%Y-%m-%d %H:%M:%S'), ' '.join(str(a) for a in argv), cwd, log), flush=True)
    with Path(log).open('wb') as out:
        if project:
            from project_views import event, refresh_from_env
            event(project,'started',argv=[str(a) for a in argv],cwd=str(cwd),log=str(log))
            refresh_from_env()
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
    if project:
        event(project,'finished',argv=[str(a) for a in argv],cwd=str(cwd),log=str(log),returncode=code)
        refresh_from_env()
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


def quantum(template, geom, cfg, directory, stage):
    directory.mkdir(parents=True, exist_ok=True)
    text = Path(template).read_text()
    if stage == 'nmr':
        text = nmr_text(text,cfg)
    if stage=='ecd':
        from module_options import ecd_text
        text=ecd_text(text,cfg)
    text = re.sub(r'%mem=.*', '%mem={}GB'.format(cfg['memory_gb']), text, flags=re.I)
    text = re.sub(r'%nprocshared=.*', '%nprocshared={}'.format(cfg['cores']), text, flags=re.I)
    text = re.sub(r'^[ \t]*0[ \t]+1[ \t]*$', '{} {}'.format(cfg['charge'], cfg['multiplicity']), text, flags=re.M)
    text = text.replace('[GEOMETRY]', geometry_text(geom))
    if stage == 'annpra_nmr':
        # Gaussian requires an empty line after the Cartesian coordinates.
        text = text.rstrip('\r\n') + '\n\n'
    if '[BASIS]' in text:
        from coupling_methods import basis_block
        kind = 'du4' if stage == 'coupling_du4' else 'bally'
        block, borrowed = basis_block(kind, [atom[0] for atom in geom])
        text = text.replace('[BASIS]', block)
        if borrowed:
            print('coupling basis: fallback basis borrowed for ' + ','.join(borrowed), flush=True)
    stem = artifact_stem(directory, cfg, 'Gau', stage)
    text = '%chk='+stem+'.chk\n' + re.sub(r'^%chk=.*\n', '', text, flags=re.M | re.I)
    inp, log, receipt = directory/(stem+'.gjf'), directory/(stem+'.log'), directory/'receipt.json'
    signature = hashlib.sha256(text.encode()).hexdigest()
    if receipt.exists():
        old = json.loads(receipt.read_text())
        require(old['input_sha256'] == signature and digest(log) == old['output_sha256'],
                'Changed input/output in {}; choose a new run directory'.format(directory))
        result=gaussian_read(log, stage)
        if stage=='ecd':
            from module_options import options
            require(len(result['transitions'])==options(cfg)['ecd_states'],'Incomplete/unexpected ECD state count')
        return result
    require(not log.exists(), 'Unfinished stage {}; archive it before retrying'.format(directory))
    # Receipts hash these exact UTF-8/LF bytes on Windows and Linux alike.
    with inp.open('w',encoding='utf-8',newline='\n') as handle:handle.write(text)
    env = os.environ.copy()
    env['NMR_DETAIL_LOG'] = '0'
    scratch = directory/'scratch'
    scratch.mkdir(exist_ok=True)
    env['GAUSS_SCRDIR'] = str(scratch.resolve())
    command([cfg['software']['g16']], directory, log, env=env, stdin=text)
    try:
        result = gaussian_read(log, stage)
    except ValueError as exc:
        if stage == 'freq' and 'imaginary/zero frequencies' in str(exc):
            save(receipt, {'input_sha256':signature,'output_sha256':digest(log),'stage':stage,'status':'rejected_frequency'})
        raise
    require(rms(geom, result['geometry']) < (100 if stage == 'opt' else 1e-4), 'Single-point geometry changed')
    if stage=='ecd':
        from module_options import options
        require(len(result['transitions'])==options(cfg)['ecd_states'],'Incomplete/unexpected ECD state count')
    save(receipt, {'input_sha256': signature, 'output_sha256': digest(log), 'stage': stage})
    return result


def orca_input(cfg, geom=None, template=None):
    from solvent_options import orca_text
    text = orca_text(Path(template or ROOT/'resources/05_tem.inp').read_text(encoding='utf-8'),cfg)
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
    from solvent_options import canonical_solvent, SOLVENTS
    text = Path(template).read_text(encoding='utf-8').replace('\r\n', '\n')
    engine = cfg.get('opt_engine', 'orca_r2scan3c')
    routes = re.findall(r'(?m)^![^\n]*', text)
    require(len(routes) == 1, 'ORCA template should contain one simple input line')
    method_line = routes[0]
    if engine in ORCA_OPT_ENGINES and ORCA_OPT_ENGINES[engine] != 'r2SCAN-3c':
        method_line = method_line.replace('r2SCAN-3c', ORCA_OPT_ENGINES[engine], 1)
    opt_solv = cfg.get('opt_solvation', 'none')
    if opt_solv == 'cpcm':
        sname = canonical_solvent(cfg.get('solvent', 'chloroform'))
        keyword = ' CPCM(' + SOLVENTS[sname][2] + ')'
        if not re.search(r'(?i)\bCPCM\(', method_line):
            method_line = method_line.rstrip() + keyword
    if method_line != routes[0]:
        text = text.replace(routes[0], method_line, 1)
    text = re.sub(r'%maxcore\s+\d+', '%maxcore {}'.format(cfg['orca_maxcore_mb']), text, flags=re.I)
    text = re.sub(r'nprocs\s+\d+', 'nprocs {}'.format(cfg['cores']), text, flags=re.I)
    text = re.sub(r'\* xyz\s+0\s+1', '* xyz {} {}'.format(cfg['charge'], cfg['multiplicity']), text)
    if geom is not None:
        text = text.replace('[GEOMETRY]', geometry_text(geom))
    return text


def _orca_env(cfg):
    env = os.environ.copy()
    env['NMR_DETAIL_LOG'] = '0'
    mpi = cfg['software']['openmpi']
    orca_dir = str(Path(cfg['software']['orca']).parent)
    env['PATH'] = mpi + '/bin:' + orca_dir + ':/usr/bin:/bin'
    env['LD_LIBRARY_PATH'] = mpi + '/lib:' + orca_dir + ':' + env.get('LD_LIBRARY_PATH', '')
    env.update(OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1', OMPI_MCA_btl='self,vader,tcp')
    return env


def orca_opt_freq(template, geom, cfg, directory, stage):
    directory.mkdir(parents=True, exist_ok=True)
    text = orca_opt_freq_input(template, cfg, geom)
    stem = artifact_stem(directory, cfg, 'Orca', stage)
    inp, log = directory / (stem + '.inp'), directory / (stem + '.log')
    xyz_out = directory / (stem + '.xyz')
    receipt = directory / 'receipt.json'
    signature = hashlib.sha256(text.encode()).hexdigest()
    if receipt.exists():
        old = json.loads(receipt.read_text())
        require(old['input_sha256'] == signature and digest(log) == old['output_sha256'],
                'Changed ORCA input/output in {}; choose a new run directory'.format(directory))
        return orca_read(log, stage, xyz_path=(xyz_out if stage == 'opt' else None))
    require(not log.exists(), 'Unfinished ORCA stage {}; archive it before retrying'.format(directory))
    with inp.open('w', encoding='utf-8', newline='\n') as handle:
        handle.write(text)
    command([cfg['software']['orca'], inp.name], directory, log, env=_orca_env(cfg))
    try:
        result = orca_read(log, stage, xyz_path=(xyz_out if stage == 'opt' else None))
    except ValueError as exc:
        if stage == 'freq' and 'imaginary/zero frequencies' in str(exc):
            save(receipt, {'input_sha256': signature, 'output_sha256': digest(log), 'stage': stage, 'status': 'rejected_frequency'})
        raise
    if stage == 'freq':
        require(rms(geom, result['geometry']) < 1e-4, 'ORCA freq geometry changed')
    save(receipt, {'input_sha256': signature, 'output_sha256': digest(log), 'stage': stage,
                   'opt_solvation': cfg.get('opt_solvation', 'none'),
                   'solvent': cfg.get('solvent', 'chloroform') if cfg.get('opt_solvation', 'none') == 'cpcm' else None})
    _cleanup_orca_scratch(directory)
    return result


def orca_sp(geom, cfg, directory):
    directory.mkdir(parents=True, exist_ok=True)
    text = orca_input(cfg,geom)
    stem = artifact_stem(directory, cfg, 'Orca', 'sp')
    inp, log = directory/(stem+'.inp'), directory/(stem+'.log')
    receipt = directory/'receipt.json'
    signature = hashlib.sha256(text.encode()).hexdigest()
    if receipt.exists():
        old = json.loads(receipt.read_text())
        require(old['input_sha256'] == signature and old['output_sha256'] == digest(log)
                and inp.is_file() and digest(inp)==signature, 'ORCA stage changed')
    else:
        require(not log.exists(), 'Unfinished ORCA stage {}; archive before retry'.format(directory))
        with inp.open('w',encoding='utf-8',newline='\n') as stream:stream.write(text)
        command([cfg['software']['orca'], inp.name], directory, log, env=_orca_env(cfg))
    output = log.read_text(errors='replace')
    values = re.findall(r'FINAL SINGLE POINT ENERGY\s+('+NUMBER+')', output)
    require('ORCA TERMINATED NORMALLY' in output and len(values) == 1, 'ORCA output invalid')
    energy = float(values[0])
    require(math.isfinite(energy), 'Invalid ORCA energy')
    from solvent_options import metadata
    save(receipt, {'input_sha256': signature, 'output_sha256': digest(log),'solvation':metadata(cfg)})
    _cleanup_orca_scratch(directory)
    return energy


def populations(records, cfg, directory):
    directory.mkdir(parents=True, exist_ok=True)
    sher = cfg['shermo']
    settings = (ROOT/'resources/shermo_settings.ini').read_text()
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
    (directory/'settings.ini').write_text(settings)
    # Run individually: explicit ID-to-energy mapping, never parse sorted percentages.
    for row in records:
        name = 'Shermo_weight_{}_{}'.format(directory.parent.name,row['id'].upper()) if cfg.get('output_layout')=='direct_v1' else row['id']
        log = directory/(name+'.log')
        argv = [cfg['software']['shermo'], row['frequency'], '-E', str(row['sp_energy'])]
        command(argv, directory, log)
        matches = re.findall(r'Sum of electronic energy and thermal correction to G:\s*('+NUMBER+')', log.read_text())
        require(len(matches) == 1, 'Expected one Shermo Gibbs energy: '+str(log))
        row['gibbs_hartree'] = float(matches[0].replace('D','E').replace('d','e'))
        require(math.isfinite(row['gibbs_hartree']), 'Nonfinite Shermo Gibbs energy')
        row['shermo_log'] = str(log)
    low = min(r['gibbs_hartree'] for r in records)
    factors = [math.exp(-(r['gibbs_hartree']-low)*627.509474/(.00198720425864083*sher['T'])) for r in records]
    total = sum(factors)
    for row, factor in zip(records, factors):
        row['weight'] = factor/total
    return sorted(records, key=lambda r: r['gibbs_hartree'])


def run_candidate(candidate, cfg, run, config_dir=None):
    from sampling import sample
    from module_options import options
    modules=options(cfg)
    source = Path(candidate['input']).resolve()
    require(source.exists(), 'Missing input '+str(source))
    run.mkdir(parents=True, exist_ok=True)
    state = run/'state.json'
    identity = {'config': calculation_config(cfg), 'candidate': candidate, 'input_sha256': digest(source),
                'resources_sha256': {p.name:digest(p) for p in (ROOT/'resources').iterdir() if p.is_file()}}
    if state.exists():
        require(json.loads(state.read_text())['identity'] == identity, 'Run configuration changed; use new run_id')
    save(state, {'identity': identity, 'status': 'running'})
    ensemble = source if source.suffix.lower() == '.xyz' else sample(source, cfg, run/'sampling')
    blocks = xyz_read(ensemble)
    electrons = sum(ELEMENTS.index(a[0]) for a in blocks[0][1])-cfg['charge']
    require(electrons >= cfg['multiplicity']-1 and (electrons-(cfg['multiplicity']-1)) % 2 == 0,
            'Electron count incompatible with charge/multiplicity')
    if modules['base']=='conformers' and modules['conformer_weight']=='gfn2_energy':
        from conformer_exports import electronic_records
        require(source.suffix.lower()!='.xyz' or cfg.get('input_energy_model')=='gfn2',
                'Fast XYZ input requires explicit input_energy_model=gfn2; arbitrary energies cannot be labelled GFN2')
        rows=electronic_records(blocks,cfg['shermo']['T'])
        save(run/'conformers.json',{'candidate':candidate['id'],'config':cfg,'ensemble_total':len(blocks),
             'dft_selected':0,'coverage_within_computed_ensemble':1.0,'records':rows,'nmr_ids':[],
             'exclusions':[],'weight_model':'gfn2_electronic_energy'})
        save(state,{'identity':identity,'status':'complete'})
        return
    stereo = json.loads((run/'sampling/stereocenters.json').read_text()) if (run/'sampling/stereocenters.json').exists() else []
    limit = cfg['max_conformers']
    require(limit == 0 or limit > 0, 'Invalid conformer cap')
    selected = select_ensemble(blocks, limit, cfg.get('gfn2_energy_window_kcal'))
    electrons = sum(ELEMENTS.index(a[0]) for a in selected[0][2])-cfg['charge']
    require(electrons >= cfg['multiplicity']-1 and (electrons-(cfg['multiplicity']-1)) % 2 == 0,
            'Electron count incompatible with charge/multiplicity')
    from sampling import _load_rdkit_ref_mol, filter_rdkit_chemistry, filter_stereochemistry
    mol2_path = run / 'sampling' / 'molecule.mol2'
    ref_info = _load_rdkit_ref_mol(source, mol2_path if mol2_path.is_file() else None, selected[0][2])
    opt_engine = cfg.get('opt_engine', 'gaussian')
    opt_templates = (('03_orca_opt_tem1.inp', '03_orca_opt_tem2.inp')
                     if opt_engine in ORCA_OPT_ENGINES
                     else ('03_tem1.gjf', '03_tem2.gjf', '03_tem3.gjf'))
    opt_rows, exclusions = [], []
    for index, comment, geom in selected:
        cid = 'c{:04d}'.format(index)
        work = run/'conformers'/cid
        work.mkdir(parents=True, exist_ok=True)
        source_name = 'Geom_source_{}_{}.xyz'.format(candidate['id'],cid.upper()) if cfg.get('output_layout')=='direct_v1' else 'source.xyz'
        (work/source_name).write_text(xyz_text(geom, comment))
        optimized = None
        current_geom = geom
        for attempt, template_name in enumerate(opt_templates, 1):
            attempt_dir = work/('opt'+str(attempt))
            try:
                if opt_engine in ORCA_OPT_ENGINES:
                    candidate_opt = orca_opt_freq(ROOT/'resources'/template_name, current_geom, cfg, attempt_dir, 'opt')
                else:
                    candidate_opt = quantum(ROOT/'resources'/template_name, current_geom, cfg, attempt_dir, 'opt')
            except ValueError as exc:
                if (attempt_dir/'receipt.json').exists() or 'Unfinished ORCA stage' in str(exc) or 'Unfinished stage' in str(exc):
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
    dedup = run/'dft_dedup'
    dedup.mkdir(exist_ok=True)
    opt_xyz = dedup/'optimized.xyz'
    opt_xyz.write_text(''.join(xyz_text(r['geometry'], str(r['opt_energy'])) for r in opt_rows))
    require(not (dedup/'cluster.xyz').exists() or (run/'conformers.json').exists(), 'Incomplete clustering stage')
    # isostat is rerun in a new private directory on resume; no stale generic output.
    cluster_dir = Path(tempfile.mkdtemp(prefix='cluster_',dir=str(dedup)))
    command([ROOT/'resources/isostat', opt_xyz, *cluster_options(cfg,'DFT'),
             '-nt', cfg['cores']], cluster_dir, cluster_dir/'isostat.log')
    kept, matched = [], set()
    for _, geom in xyz_read(cluster_dir/'cluster.xyz'):
        distances = sorted((rms(geom, r['geometry']), r['id'], r) for r in opt_rows)
        distance, cid, row = distances[0]
        require(distance < 1e-4 and cid not in matched, 'Cannot uniquely map DFT cluster to parent ID')
        matched.add(cid)
        kept.append(row)
    exclusions += [{'id': r['id'], 'reason': 'DFT isostat duplicate/threshold exclusion'} for r in opt_rows if r['id'] not in matched]
    sp_before_freq = bool(cfg.get('sp_before_freq', False))
    if sp_before_freq:
        for row in kept:
            work = run/'conformers'/row['id']
            row['sp_energy'] = orca_sp(row['geometry'], cfg, work/'sp')
        sp_win = cfg.get('sp_freq_window_kcal')
        if sp_win is not None and len(kept) > 1:
            min_sp = min(r['sp_energy'] for r in kept)
            win_val = float(sp_win)
            sp_kept = []
            for row in kept:
                rel_sp = (row['sp_energy'] - min_sp) * 627.509474
                if rel_sp <= win_val + 1e-12:
                    sp_kept.append(row)
                else:
                    exclusions.append({'id': row['id'], 'reason': 'SP energy window exclusion (ΔE_SP = {:.2f} kcal/mol > {:.2f})'.format(rel_sp, win_val)})
            kept = sp_kept
    records = []
    for row in kept:
        work = run/'conformers'/row['id']
        try:
            if opt_engine in ORCA_OPT_ENGINES:
                freq = orca_opt_freq(ROOT/'resources/04_orca_freq_tem.inp', row['geometry'], cfg, work/'freq', 'freq')
            else:
                freq = quantum(ROOT/'resources/04_tem.gjf', row['geometry'], cfg, work/'freq', 'freq')
        except ValueError as exc:
            if 'imaginary/zero frequencies' not in str(exc):
                raise
            exclusions.append({'id': row['id'], 'reason': str(exc)})
            continue
        freq_dir = work/'freq'
        freq_sw = 'Orca' if opt_engine in ORCA_OPT_ENGINES else 'Gau'
        row.update(frequency=str(freq_dir/(artifact_stem(freq_dir,cfg,freq_sw,'freq')+'.log')), geometry=freq['geometry'])
        if not sp_before_freq:
            row['sp_energy'] = orca_sp(row['geometry'], cfg, work/'sp')
        records.append(row)
    require(bool(records), 'No frequency-qualified conformers')
    records = populations(records, cfg, run/'shermo')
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
        for method in ([mid for mid in cfg['methods'] if mid != annpra_nmr.NUMBER]
                       if modules['base']=='nmr' else []):
            directory = run/'conformers'/row['id']/('nmr'+method)
            quantum(ROOT/'resources'/('06_tem'+template_method(method,cfg)+'_nmr.gjf'), row['geometry'], cfg, directory, 'nmr')
            row['nmr'][method] = str(directory/(artifact_stem(directory,cfg,'Gau',directory.name)+'.log'))
        if modules['ann_pra'] and modules['base']=='nmr':
            # The fourth set is part of the ANN-PRA switch: gas-phase GIAO at the training
            # level, stored as method 04 so DP4+, the exports and the spectra treat it as a
            # branch of its own.  It runs through a dedicated template because nmr_text()
            # insists on exactly one SCRF line and this level is deliberately gas phase.
            directory = run/'conformers'/row['id']/('nmr'+annpra_nmr.NUMBER)
            quantum(ROOT/annpra_nmr.TEMPLATE, row['geometry'], cfg, directory, 'annpra_nmr')
            row['nmr'][annpra_nmr.NUMBER] = str(
                directory/(artifact_stem(directory,cfg,'Gau','annpra_nmr')+'.log'))
        if modules['coupling']:
            row['coupling']={}
            c_stages = [('coupling','08_coupling_fc.gjf'),('coupling_du4','08_coupling_du4.gjf')]
            if cfg.get('coupling_mode', 'legacy_dj') != 'bally_du4':
                c_stages.append(('coupling_shielding','08_coupling_shielding.gjf'))
            for stage,template in c_stages:
                directory=run/'conformers'/row['id']/stage
                quantum(ROOT/'resources'/template,row['geometry'],cfg,directory,stage)
                row['coupling'][stage]=str(directory/(artifact_stem(directory,cfg,'Gau',directory.name)+'.log'))
        if modules['ecd']:
            row['ecd']={}
            for method in modules['ecd_methods']:
                directory=run/'conformers'/row['id']/('ecd'+method)
                quantum(ROOT/'resources'/('07_tem'+method+'_ecd.gjf'),row['geometry'],cfg,directory,'ecd')
                row['ecd'][method]=str(directory/(artifact_stem(directory,cfg,'Gau',directory.name)+'.log'))
    save(run/'conformers.json', {'candidate': candidate['id'], 'config': cfg, 'ensemble_total': len(blocks),
         'dft_selected': len(selected), 'coverage_within_computed_ensemble': covered,
         'records': records, 'nmr_ids': [r['id'] for r in chosen], 'exclusions': exclusions,
         'weight_model':'orca_shermo_free_energy'})
    save(state, {'identity': identity, 'status': 'complete'})


UNSUPPORTED_ELEMENTS = {
    'I': '碘（I）不在支持范围：内置 6-31G/6-311G 模板不覆盖 I，缺少自旋–轨道屏蔽修正，'
         'DP4+/STS 标度也未针对该类体系验证。请去掉碘，或改用专门的处理方案。',
}


def input_elements(path):
    """Explicit element symbols from a geometry file (PDB or XYZ/MOL-like)."""
    path = Path(path); text = path.read_text(encoding='utf-8-sig')
    if path.suffix.lower() == '.pdb':
        result = [line[76:78].strip().title() for line in text.splitlines()
                  if line.startswith(('ATOM  ', 'HETATM'))]
    else:
        result = []
        for line in text.splitlines():
            fields = line.split()
            if len(fields) != 4 or not re.fullmatch(r'[A-Z][a-z]?', fields[0]):
                continue
            try:
                [float(v) for v in fields[1:]]
            except ValueError:
                continue
            result.append(fields[0])
    if not result or any(not x for x in result):
        raise ValueError('Cannot determine explicit input elements: '+str(path))
    return result


def validate_config(cfg):
    from module_options import validate
    validate(cfg)
    require(cfg.get('output_layout') in (None,'direct_v1'), 'Unknown output layout')
    require(all(isinstance(cfg[k],int) and not isinstance(cfg[k],bool)
                for k in ['charge','multiplicity','cores','memory_gb','orca_maxcore_mb','max_conformers']),
            'Charge, multiplicity, resources and conformer cap must be integers')
    require(cfg['cores'] > 0 and cfg['memory_gb'] > 0, 'Invalid resources')
    require(cfg['max_conformers'] >= 0 and cfg['orca_maxcore_mb'] > 0, 'Invalid conformer cap/MaxCore')
    require(isinstance(cfg.get('md_threads',4),int) and 0 < cfg.get('md_threads',4) <= cfg['cores'], 'Invalid MD thread count')
    require(cfg['orca_maxcore_mb']*cfg['cores'] < cfg['memory_gb']*1024*.85, 'ORCA MaxCore leaves insufficient memory margin')
    require(0 < cfg['population_coverage'] <= 1, 'Coverage must be (0,1]')
    allowed_methods = {'01','02','03'}
    if (cfg.get('modules') or {}).get('ann_pra'):
        allowed_methods.add(annpra_nmr.NUMBER)
    require(cfg['methods'] and set(cfg['methods']) <= allowed_methods, 'Unknown method')
    require(len(set(cfg['methods'])) == len(cfg['methods']), 'Duplicate NMR method')
    require(cfg['charge'] == int(cfg['charge']) and cfg['multiplicity'] >= 1, 'Invalid charge/spin')
    from solvent_options import canonical_solvent, orca_model
    canonical_solvent(cfg.get('solvent','chloroform'))
    orca_model(cfg)
    require(all(isinstance(cfg['shermo'][k],(int,float)) and not isinstance(cfg['shermo'][k],bool)
                and math.isfinite(cfg['shermo'][k]) and cfg['shermo'][k]>0 for k in ('T','P')),
            'Invalid thermochemistry state')
    require(cfg['candidates'], 'No candidates supplied')
    require(len(cfg['md_seeds']) == 3 and len(set(cfg['md_seeds'])) == 3
            and all(isinstance(v,int) and not isinstance(v,bool) and -2147483648 <= v <= 2147483647 and v != -1
                    for v in cfg['md_seeds']), 'Three distinct fixed MD seeds required')
    require(isinstance(cfg['grompp_maxwarn'],int) and cfg['grompp_maxwarn'] >= 0, 'Invalid grompp warning limit')
    require(0 <= cfg['resp2']['delta'] <= 1 and cfg['resp2']['solvent'] == 'water', 'RESP2 requires delta in [0,1] and water')
    opt_engine = cfg.get('opt_engine', 'gaussian')
    require(opt_engine in (('gaussian',) + tuple(ORCA_OPT_ENGINES)),
            'opt_engine must be one of gaussian, ' + ', '.join(ORCA_OPT_ENGINES))
    opt_solvation = cfg.get('opt_solvation', 'none')
    require(opt_solvation in ('none', 'cpcm'), 'opt_solvation must be none or cpcm')
    budget_profile = cfg.get('budget_profile', 'custom')
    require(budget_profile in ('rigid', 'flexible', 'custom'), 'budget_profile must be rigid, flexible or custom')
    window = cfg.get('gfn2_energy_window_kcal')
    if window is not None:
        require(isinstance(window, (int, float)) and not isinstance(window, bool) and math.isfinite(window) and window > 0,
                'gfn2_energy_window_kcal must be a finite positive number or null')
    if 'md_max_frames' in cfg and cfg['md_max_frames'] is not None:
        require(isinstance(cfg['md_max_frames'], int) and not isinstance(cfg['md_max_frames'], bool) and cfg['md_max_frames'] >= 0,
                'md_max_frames must be a non-negative integer')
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
    coupling_mode = cfg.get('coupling_mode', 'legacy_dj')
    require(coupling_mode in ('legacy_dj', 'bally_du4'), 'coupling_mode must be legacy_dj or bally_du4')
    sampling_charge = cfg.get('sampling_charge', 'resp2')
    require(sampling_charge in ('xtb', 'resp2'), 'sampling_charge must be xtb or resp2')
    if 'merge_md_trajectories' in cfg:
        require(isinstance(cfg['merge_md_trajectories'], bool), 'merge_md_trajectories must be boolean')
    if 'gmx_thread_mode' in cfg:
        require(cfg['gmx_thread_mode'] in ('thread_mpi', 'mpi'), 'gmx_thread_mode must be thread_mpi or mpi')
    for flag in ('allow_cross_class_candidates', 'auto_swap_diastereotopic', 'exclude_exchangeable_h',
                 'auto_assign_unassigned'):
        if flag in cfg:
            require(isinstance(cfg[flag], bool), flag + ' must be boolean')
    if 'openconf' in cfg and cfg['openconf'] is not None:
        oc = cfg['openconf']
        require(isinstance(oc, dict), 'openconf must be a mapping')
        require(isinstance(oc.get('enabled', False), bool), 'openconf.enabled must be boolean')
        require(isinstance(oc.get('max_out', 50), int) and not isinstance(oc.get('max_out', 50), bool) and oc.get('max_out', 50) > 0,
                'openconf.max_out must be a positive integer')
        require(isinstance(oc.get('random_seed', 64281), int) and not isinstance(oc.get('random_seed', 64281), bool),
                'openconf.random_seed must be an integer')
        require(isinstance(oc.get('preset', 'ensemble'), str) and bool(oc.get('preset', 'ensemble').strip()),
                'openconf.preset must be a non-empty string')
    validate_choices(cfg)
    parameters = json.loads((ROOT/'calibration.json').read_text())
    branches = set()
    for branch in cfg['postprocessing']:
        kind, method = branch['kind'], branch['method']
        require(kind in ('dp4','dp4plus','sts') and method in cfg['methods'], 'Unknown/disabled postprocessing branch')
        require((kind,method) not in branches, 'Duplicate postprocessing output')
        branches.add((kind,method))
        group = {'dp4':'dp4_classic','dp4plus':'dp4','sts':'sts'}[kind]
        require(branch['parameter_key'] in parameters[group], 'Unknown calibration parameter key')
        require(isinstance(branch.get('allow_exploratory',False),bool), 'allow_exploratory must be a boolean')
        if kind == 'dp4plus' and method == annpra_nmr.NUMBER:
            require(branch['parameter_key'] == annpra_nmr.parameter_key(),
                    'The fourth set uses the gas-phase mPW1PW91/6-31G(d) parameters')
        elif kind == 'dp4plus':
            expected = {mid:f+'|PCM|'+b for mid,(f,b,k) in method_map(cfg).items() if k=='dp4plus'}
            require(branch['parameter_key'] == expected.get(method), 'DP4+ parameter does not match this NMR template')
        if kind == 'sts':
            from solvent_options import sts_parameter_key
            expected_sts = sts_parameter_key(cfg.get('solvent', 'chloroform'))
            require(method_map(cfg)[method][2] == 'sts' and branch['parameter_key'] in (expected_sts, 'CDCl3'),
                    'STS requires the wB97XD branch and a matching STS solvent parameter key')
    for c in cfg['candidates']:
        require(re.fullmatch(r'[A-Za-z0-9_-]+', c['id']) is not None, 'Unsafe candidate ID')
    require(len(set(c['id'] for c in cfg['candidates'])) == len(cfg['candidates']), 'Duplicate candidate ID')


def module_preflight(cfg, config_dir, modules):
    """Fail closed on missing inputs of the optional quality-control modules."""
    from module_options import analysis
    settings = analysis(cfg)
    if modules['spectra']:
        require((ROOT/'calibration.json').is_file(), 'Missing calibration table for spectra')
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
        from ann_pra import network_path
        network = network_path(cfg, config_dir)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check','run','post','unlock'])
    parser.add_argument('config')
    parser.add_argument('--candidate', help='run: execute only one candidate ID (per-candidate lock, skips postprocessing)')
    parser.add_argument('--candidates', help='run: comma-separated candidate subset (batch lock, skips postprocessing)')
    parser.add_argument('--force', action='store_true',
                        help='unlock: release the gate even when its owner still looks alive')
    args = parser.parse_args()
    config_path = Path(args.config).resolve()
    cfg = json.loads(config_path.read_text(encoding='utf-8'))
    for c in cfg['candidates']:
        c['input'] = str((config_path.parent/c['input']).resolve())
    cfg['output'] = str((config_path.parent/cfg['output']).resolve())
    if cfg.get('output_layout')=='direct_v1':
        require(cfg['output']==str(config_path.parent/'过程文件') and not (config_path.parent/'过程文件').is_symlink(),
                'Direct layout requires a real project/过程文件 directory')
    if args.action=='unlock':
        guard_name = '.workflow.guard_' + args.candidate if args.candidate else '.workflow.guard'
        unlock_project(cfg['output'], force=args.force, guard_name=guard_name)
        return
    validate_config(cfg)
    require(not (args.candidate and args.candidates), '--candidate and --candidates are mutually exclusive')
    batch = [item.strip() for item in (args.candidates or '').split(',') if item.strip()]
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
    if args.action == 'check':
        from module_options import options
        modules=options(cfg)
        quick=modules['base']=='conformers' and modules['conformer_weight']=='gfn2_energy'
        pdb=any(not c['input'].lower().endswith('.xyz') for c in cfg['candidates'])
        for name, path in cfg['software'].items():
            if quick and (not pdb or name in ('orca','openmpi','shermo')):continue
            resolved = path if Path(path).is_absolute() else shutil.which(path)
            require(resolved and Path(resolved).exists(), 'Missing {}: {}'.format(name,path))
            if name != 'openmpi':
                require(os.access(resolved,os.X_OK), 'Software not executable: '+path)
        if pdb and cfg.get('sampling_charge', 'resp2') == 'xtb':
            xtb_cfg = cfg['software'].get('xtb')
            xtb_resolved = (xtb_cfg if Path(xtb_cfg).is_absolute() else shutil.which(xtb_cfg)) if xtb_cfg else shutil.which('xtb')
            require(xtb_resolved and Path(xtb_resolved).exists() and os.access(xtb_resolved, os.X_OK),
                    'sampling_charge=xtb requires executable xtb in software.xtb or PATH')
        import numpy
        import openpyxl
        if modules['ecd']:
            import matplotlib
        opt_engine = cfg.get('opt_engine', 'gaussian')
        req_templates = ['05_tem.inp','06_tem01_nmr.gjf','06_tem02_nmr.gjf','06_tem03_nmr.gjf',
                         'isostat','sobtop','atomtype','shermo_settings.ini']
        if opt_engine in ORCA_OPT_ENGINES:
            req_templates += ['03_orca_opt_tem1.inp','03_orca_opt_tem2.inp','04_orca_freq_tem.inp']
        else:
            req_templates += ['03_tem1.gjf','03_tem2.gjf','03_tem3.gjf','04_tem.gjf']
        for filename in req_templates:
            require((ROOT/'resources'/filename).exists(), 'Missing workflow resource '+filename)
        c_templates = (['08_coupling_fc.gjf','08_coupling_du4.gjf'] + ([] if cfg.get('coupling_mode', 'legacy_dj') == 'bally_du4' else ['08_coupling_shielding.gjf'])) if modules['coupling'] else []
        for filename in c_templates + (['07_tem'+m+'_ecd.gjf' for m in modules['ecd_methods']] if modules['ecd'] else []):
            require((ROOT/'resources'/filename).exists(),'Missing module template '+filename)
        module_preflight(cfg, config_path.parent, modules)
        for c in cfg['candidates']:
            require(Path(c['input']).exists(), 'Missing input '+c['input'])
            elems = input_elements(c['input'])
            for element in elems:
                require(element not in UNSUPPORTED_ELEMENTS,
                        UNSUPPORTED_ELEMENTS.get(element, 'Unsupported element '+element))
            heavy_halogens = sorted(set(elems) & {'Br', 'Cl'})
            if heavy_halogens:
                print('[HALA WARNING] Candidate {}: contains halogen(s) {}; non-relativistic DFT NMR ignores spin-orbit HALA shielding on alpha-C (often +5~+30 ppm for C-Br). Inspect STS C-Br/C-Cl corrections and DP4+ sensitivity.'.format(
                    c['id'], ','.join(heavy_halogens)), flush=True)
            if c['input'].lower().endswith('.xyz'):
                blocks=xyz_read(c['input'])
                if quick:
                    require(cfg.get('input_energy_model')=='gfn2','Fast XYZ input requires explicit input_energy_model=gfn2')
                    for comment,_ in blocks:ensemble_energy(comment)
                select_ensemble(blocks, cfg['max_conformers'], cfg.get('gfn2_energy_window_kcal'))
            else:
                for filename in ['md01.mdp','md02.mdp','md03.mdp','sobtop.ini','mol2_xyz','xyz2QC','bonded_param.dat',
                                 'assign_AT.dat','ATOMTYPE_GFF.DEF','LJ_param.dat']:
                    require((ROOT/'resources'/filename).exists(), 'Missing sampling resource '+filename)
                from sampling import md_parameters
                for i,seed in enumerate(cfg['md_seeds'],1):
                    md_parameters((ROOT/'resources'/('md%02d.mdp'%i)).read_text(),seed)
        print('Configuration and input checks passed; no computation submitted')
        return
    output = Path(cfg['output'])
    if args.action == 'run' and args.candidate:
        guard_name = '.workflow.guard_' + args.candidate
    elif args.action == 'run' and batch:
        digest8 = hashlib.sha256(','.join(sorted(batch)).encode('utf-8')).hexdigest()[:8]
        guard_name = '.workflow.guard_batch_' + digest8
    else:
        guard_name = '.workflow.guard'
    with output_lock(output, guard_name=guard_name):
        execute(args.action,cfg,output,config_path.parent,candidate_id=args.candidate,
                candidate_ids=batch or None)


def execute(action,cfg,output,config_dir,candidate_id=None,candidate_ids=None):
    if action == 'run':
        require(bool(os.environ.get('PBS_JOBID')) or cfg.get('allow_local_compute') is True,
                'Computations require a PBS allocation')
        if os.environ.get('PBS_JOBID'):
            nodefile = Path(os.environ.get('PBS_NODEFILE','/nonexistent-pbs-nodefile'))
            require(nodefile.is_file(), 'PBS_NODEFILE is required to verify the actual single-node allocation')
            slots = [line.strip() for line in nodefile.read_text().splitlines() if line.strip()]
            require(slots and len(set(slots)) == 1 and cfg['cores'] <= len(slots),
                    'This workflow requires enough allocated CPU slots on one node')
            if Path('/proc/meminfo').exists():
                available = re.search(r'^MemAvailable:\s+(\d+)',Path('/proc/meminfo').read_text(),re.M)
                require(available and int(available[1]) > (cfg['memory_gb']+4)*1024*1024,
                        'Node available memory is below application memory plus safety margin')
        selected = [candidate_id] if candidate_id else list(candidate_ids or [])
        targets = [c for c in cfg['candidates'] if c['id'] in selected] if selected else cfg['candidates']
        for candidate in targets:
            run_candidate(candidate, cfg, output/candidate['id'], config_dir)
        if selected:
            print('Candidate {} complete; postprocessing deferred until all candidates finish.'.format(
                ','.join(c['id'] for c in targets)), flush=True)
            return
    from module_options import options
    modules=options(cfg)
    for c in cfg['candidates']:
        state=output/c['id']/'state.json'
        require(state.is_file() and json.loads(state.read_text())['status']=='complete','All candidates must be complete before postprocessing')
    if modules['base']=='nmr':
        from postprocess import export
        export(cfg, output, config_dir)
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


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit('STOP: '+str(exc))
