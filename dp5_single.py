"""Opt-in DP5 bridge for one candidate from existing method 02 results."""
import argparse
import csv
import hashlib
import importlib.util
import json
import math
import os
import re
import signal
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

RESOURCES = ('DP5.py', 'folded_scaled_errors.p', 'atomic_reps.gz',
             'c_w_kde_mean_s_0.025.p', 'i_w_kde_mean_s_0.025.p')


def digest(path):
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(block)
    return sha.hexdigest()


def table(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def prepare(folder, manifest_path, candidate):
    results = read_json(folder/'comparison_results.json')
    records = read_json(manifest_path)['records']
    state = {row['id']: row for row in records}
    manifest_hash = digest(manifest_path)
    require(any(p['candidate'] == candidate and p['manifest_sha256'] == manifest_hash
                for p in results['provenance']), 'Conformer manifest differs from the comparison source')
    method_input = folder/'method02_comparison_input.csv'
    require(method_input.is_file(), '缺少方法 02 有效比较输入')
    comparison = [row for row in table(method_input) if row['nucleus'] == 'C']
    assignments = {row['signal']: row['atoms'] for row in table(folder/'assignment_snapshot.csv')
                   if (row['candidate'], row['method'], row['nucleus']) == (candidate, '02', 'C')}
    require(len(comparison) >= 3 and all(row['signal'] in assignments and candidate in row
            for row in comparison), 'Need three or more assigned method 02 carbon signals')
    require(all(atom.isdecimal() and int(atom) > 0 for atom in assignments.values()),
            'DP5 preview requires a single carbon atom per assigned peak')
    signals = [{'signal': row['signal'], 'atom': int(assignments[row['signal']]),
                'experimental_ppm': float(row['experimental_ppm'])} for row in comparison]
    require(len({row['atom'] for row in signals}) == len(signals), 'Repeated assigned carbon atom')
    require(len({row['experimental_ppm'] for row in signals}) >= 3
            and all(math.isfinite(row['experimental_ppm']) for row in signals),
            'DP5 requires distinct finite shifts')
    raw = folder/'per_conformer_shielding.csv'
    grouped = {}
    for row in table(raw):
        if (row['candidate'], row['method'], row['element']) != (candidate, '02', 'C'):
            continue
        group = grouped.setdefault(row['conformer'], {'atoms': {}, 'weight': float(row['weight']),
                                                       'source_sha256': row['source_sha256']})
        atom = int(row['atom'])
        require(atom not in group['atoms'] and float(row['weight']) == group['weight']
                and row['source_sha256'] == group['source_sha256'], 'Inconsistent conformer shielding rows')
        group['atoms'][atom] = float(row['shielding_ppm'])
    conformers = []
    for cid, group in grouped.items():
        record = state[cid]
        geometry = record['geometry']
        require(math.isclose(group['weight'], record['nmr_weight'], abs_tol=1e-12)
                and group['weight'] >= 0, 'Conformer weight differs from the source manifest')
        require(all(s['atom'] <= len(geometry) and geometry[s['atom'] - 1][0] == 'C'
                    and s['atom'] in group['atoms'] for s in signals), 'Carbon atom/geometry mismatch')
        shifts = [group['atoms'][s['atom']] for s in signals]
        require(all(math.isfinite(v) for v in shifts), 'Invalid shielding')
        conformers.append({'id': cid, 'weight': group['weight'], 'geometry': geometry,
                           'shieldings': shifts, 'source_sha256': group['source_sha256']})
    require(conformers and {row['id'] for row in conformers} == set(read_json(manifest_path)['nmr_ids'])
            and math.isclose(sum(c['weight'] for c in conformers), 1.0, abs_tol=1e-8),
            'Method 02 comparison does not cover the complete weighted conformer set')
    for i, row in enumerate(comparison):
        mean = sum(c['weight']*c['shieldings'][i] for c in conformers)
        require(math.isclose(mean, float(row[candidate]), abs_tol=1e-8),
                'Weighted shielding differs from the effective comparison input')
    return {'schema_version': 1, 'candidate': candidate, 'method': '02',
            'calibration_status': 'exploratory_custom_protocol', 'solvent': results.get('solvent'),
            'signals': signals, 'conformers': conformers, 'manifest_sha256': manifest_hash,
            'shielding_table_sha256': digest(raw), 'assignment_sha256': digest(folder/'assignment_snapshot.csv'),
            'method_input_sha256': digest(method_input)}


def score(data, upstream, pins):
    # Official resources include executable Python and pickle data. Verify pinned copies before import.
    fingerprints = {name: digest(upstream/name) for name in RESOURCES}
    require(all(fingerprints[name] == pins['sha256'].get(name) for name in RESOURCES),
            'Official DP5 resource fingerprint mismatch')
    require(data['schema_version'] == 1 and data['method'] == '02', 'Unsupported DP5 input')
    sizes = {len(c['geometry']) for c in data['conformers']}
    require(len(sizes) == 1 and 0 < next(iter(sizes)) < 86,
            'Large-molecule DP5 fragmentation is not validated in this preview')
    import numpy as np
    import qml
    import tempfile

    spec = importlib.util.spec_from_file_location('goodman_dp5', upstream/'DP5.py')
    dp5 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dp5)
    n_atoms = next(iter(sizes))
    model = dp5.DP5data(upstream, n_atoms)
    model.Cexp = [[row['experimental_ppm'] for row in data['signals']]]
    model.ConfCshifts = [[c['shieldings'] for c in data['conformers']]]
    model.AtomReps = [[]]
    with tempfile.TemporaryDirectory() as folder:
        xyz = Path(folder)/'conformer.xyz'
        for conformer in data['conformers']:
            xyz.write_text(str(n_atoms)+'\n\n'+'\n'.join(' '.join(map(str, atom))
                           for atom in conformer['geometry'])+'\n', encoding='utf-8')
            mol = qml.Compound(xyz=str(xyz))
            mol.generate_fchl_representation(max_size=86, cut_distance=dp5.c_distance)
            model.AtomReps[0].append([mol.representation[row['atom']-1] for row in data['signals']])
    isomers = [SimpleNamespace(Populations=[c['weight'] for c in data['conformers']])]
    model = dp5.kde_probs(isomers, model, 0.025)
    saturated_indices = set()
    if getattr(model, 'ScaledAtomProbs', None):
        # ScaledAtomProbs is [isomer][conformer][atom]; clamp atom-level values and keep the shape.
        def clamp_row(values):
            out = []
            for idx, prob in enumerate(values):
                if isinstance(prob, (list, tuple)) or (hasattr(prob, '__len__')
                                                       and not isinstance(prob, (str, bytes))):
                    out.append(clamp_row(prob))
                else:
                    val = float(prob)
                    if val > 1.0:
                        saturated_indices.add(idx)
                        val = 1.0
                    elif val < 0.0:
                        val = 0.0
                    out.append(val)
            return out
        model.ScaledAtomProbs = [clamp_row(isomer_probs) for isomer_probs in model.ScaledAtomProbs]
    model = dp5.BoltzmannWeight_DP5(isomers, model)
    model = dp5.Calculate_DP5(model)
    model = dp5.Rescale_DP5(model, SimpleNamespace(ScriptDir=upstream))
    value = float(model.DP5scaledprobs[0])
    site_values = np.asarray(model.BScaledAtomProbs[0], dtype=float)
    base_meta = {'schema_version': 1, 'candidate': data['candidate'], 'method': data['method'],
                 'shielding_table_sha256': data['shielding_table_sha256'],
                 'assignment_sha256': data['assignment_sha256'],
                 'upstream_commit': pins['commit'], 'resource_sha256': fingerprints,
                 **{key: data[key] for key in ('method_input_sha256', 'manifest_sha256') if key in data}}
    if len(site_values) != len(data['signals']):
        return {**base_meta, 'calibration_status': 'degraded_length_mismatch',
                'degraded_reason': 'length_mismatch', 'dp5_score': None,
                'signals': [dict(row, compatibility=None) for row in data['signals']]}
    if not np.isfinite(site_values).all():
        clean_sites = [float(v) if math.isfinite(float(v)) else 0.0 for v in site_values]
        return {**base_meta, 'calibration_status': 'degraded_site_nan_or_underflow',
                'degraded_reason': 'site_nan_or_underflow', 'dp5_score': 0.0,
                'signals': [dict(row, compatibility=v) for row, v in zip(data['signals'], clean_sites)]}
    if not math.isfinite(value):
        return {**base_meta, 'calibration_status': 'degraded_saturated_total_nan',
                'degraded_reason': 'saturated_total_nan', 'dp5_score': 0.0,
                'signals': [dict(row, compatibility=float(v)) for row, v in zip(data['signals'], site_values)]}
    if saturated_indices:
        return {**base_meta, 'calibration_status': 'degraded_saturated',
                'degraded_reason': 'saturated_probability_clamped', 'dp5_score': value,
                'saturated_sites': [data['signals'][i]['signal'] for i in sorted(saturated_indices)],
                'signals': [dict(row, compatibility=float(v)) for row, v in zip(data['signals'], site_values)]}
    return {**base_meta, 'calibration_status': 'exploratory_custom_protocol', 'dp5_score': value,
            'signals': [dict(row, compatibility=float(v)) for row, v in zip(data['signals'], site_values)]}


def score_comparison(comparison, process_dir, upstream, pins):
    """Score each candidate independently and record any unavailable result."""
    results = read_json(comparison/'comparison_results.json')
    expected = sorted({row['candidate'] for row in results['provenance']})
    require(bool(expected), 'Comparison has no candidate provenance')
    status = {}
    for candidate in expected:
        require(candidate not in ('.', '..') and Path(candidate).name == candidate,
                'Invalid candidate path')
        path = comparison/f'dp5_single_{candidate}.json'
        try:
            data = prepare(comparison, process_dir/candidate/'conformers.json', candidate)
            result = score(data, upstream, pins)
            encoded = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)+'\n'
            temporary = path.with_suffix('.tmp')
            temporary.write_text(encoded, encoding='utf-8')
            temporary.replace(path)
        except Exception as exc:  # 隔离单候选外部打分失败，不中止整批（A4）；原因如实记录。
            status[candidate] = {'status': 'unavailable', 'reason': f'{type(exc).__name__}: {exc}'}
        else:
            status[candidate] = {'status': 'scored', 'file': path.name}
    return status


def _external_score(executable, upstream, pins, input_path, output_path, timeout):
    command = [str(executable), '-B', str(Path(__file__).resolve()), 'score',
               str(input_path), str(upstream), str(pins), str(output_path)]
    # Keep child scratch and its log next to the staged input, not on the login node's /tmp.
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1',
               TMPDIR=str(input_path.parent))
    with tempfile.TemporaryFile(dir=input_path.parent) as log:
        with subprocess.Popen(command, env=env, stdout=log, stderr=log,
                              start_new_session=(os.name == 'posix')) as child:
            try:
                code = child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                if os.name == 'posix':
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    child.kill()
                child.wait()
                raise RuntimeError(f'DP5 评分超时（{timeout} 秒）') from None
        if code:
            log.seek(max(0, log.tell()-4096))
            lines = log.read().decode('utf-8', errors='replace').strip().splitlines()
            raise RuntimeError(f'DP5 退出码 {code}：'+(lines[-1] if lines else '无诊断信息'))


def _runtime_paths(config_dir):
    python, upstream = os.environ.get('DP5_PYTHON'), os.environ.get('DP5_UPSTREAM')
    if python or upstream:
        return python, upstream  # Explicit overrides must be supplied as a pair.
    site = config_dir/'dp5_runtime.json'
    if not site.exists():
        return None, None
    data = read_json(site)
    require(isinstance(data, dict) and set(data) == {'python', 'upstream'}
            and all(isinstance(value, str) and Path(value).is_absolute() for value in data.values()),
            'dp5_runtime.json 必须提供 python 和 upstream 两个绝对路径')
    return data['python'], data['upstream']


def auto_score(comparison, process_dir, candidates, *, independent_assignments=True, timeout=600):
    """Run before HTML generation; one isolated process per candidate."""
    comparison, process_dir = Path(comparison).resolve(), Path(process_dir).resolve()
    config_dir = Path(__file__).resolve().parent/'config'
    runtime_error = None
    try:
        python, upstream = _runtime_paths(config_dir)
    except (OSError, ValueError) as exc:
        python, upstream = None, None
        runtime_error = str(exc)
    pins = os.environ.get('DP5_PINS') or config_dir/'dp5_goodman_b6cf559.json'
    status = {}
    for candidate in candidates:
        if not independent_assignments:
            status[candidate] = {'status': 'ineligible', 'reason': '仅有 SELF-02 模型自动归属，缺少独立实验归属'}
            continue
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', candidate):
            status[candidate] = {'status': 'ineligible', 'reason': '候选 ID 不适用于 DP5 文件名'}
            continue
        try:
            data = prepare(comparison, process_dir/candidate/'conformers.json', candidate)
            sizes = {len(c['geometry']) for c in data['conformers']}
            require(len(sizes) == 1 and 0 < next(iter(sizes)) < 86,
                    '当前 DP5 不支持 ≥86 个显式原子或构象原子数不一致')
        except (ValueError, KeyError, OSError) as exc:
            status[candidate] = {'status': 'ineligible', 'reason': str(exc)}
            continue
        if not python or not upstream:
            status[candidate] = {'status': 'not_configured', 'reason': (
                'DP5 站点配置无效：'+runtime_error if runtime_error else
                '未配置 DP5 运行环境：请配置 dp5_runtime.json 或同时设置 DP5_PYTHON / DP5_UPSTREAM')}
            continue
        name = f'dp5_single_{candidate}.json'
        try:
            with tempfile.TemporaryDirectory(prefix='.dp5-', dir=comparison, ignore_cleanup_errors=True) as scratch:
                input_path, output_path = Path(scratch)/'input.json', Path(scratch)/name
                input_path.write_text(json.dumps(data, allow_nan=False), encoding='utf-8')
                _external_score(python, upstream, pins, input_path, output_path, timeout)
                result = read_json(output_path)
                require(result.get('candidate') == candidate and result.get('input_sha256') == digest(input_path),
                        'DP5 返回结果的候选或输入指纹不符')
                output_path.replace(comparison/name)
        except (OSError, ValueError, RuntimeError) as exc:
            status[candidate] = {'status': 'failed', 'reason': str(exc)}
        else:
            status[candidate] = {'status': 'scored', 'file': name}
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=comparison, delete=False) as handle:
        json.dump(status, handle, ensure_ascii=False, indent=2)
    Path(handle.name).replace(comparison/'dp5_batch_status.json')
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    prep = sub.add_parser('prepare')
    prep.add_argument('comparison', type=Path)
    prep.add_argument('conformers', type=Path)
    prep.add_argument('candidate')
    backend = sub.add_parser('score')
    backend.add_argument('input', type=Path)
    backend.add_argument('trusted_upstream', type=Path)
    backend.add_argument('pins', type=Path)
    batch = sub.add_parser('batch')
    batch.add_argument('comparison', type=Path)
    batch.add_argument('process_dir', type=Path)
    batch.add_argument('trusted_upstream', type=Path)
    batch.add_argument('pins', type=Path)
    for command in (prep, backend, batch):
        command.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output already exists')
    if args.action == 'prepare':
        result = prepare(args.comparison, args.conformers, args.candidate)
    elif args.action == 'score':
        result = score(read_json(args.input), args.trusted_upstream.resolve(), read_json(args.pins))
        result['input_sha256'] = digest(args.input)
    else:
        result = score_comparison(args.comparison, args.process_dir, args.trusted_upstream.resolve(), read_json(args.pins))
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


if __name__ == '__main__':
    main()
