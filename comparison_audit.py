"""Record evidence and provenance for a comparison without changing its scores."""
from collections import defaultdict
import csv
import importlib.metadata
import json
from math import fsum, sqrt
from pathlib import Path
import platform

from science_runtime import digest
from project_files import atomic_text

ROOT = Path(__file__).resolve().parent
PREVIEW = 'V5.0-ORCA7'
COUPLING_FIELDS = ('candidate', 'conformer', 'stage', 'sha256')


def _read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.is_file() else {}


def _metrics(errors, field):
    n = len(errors)
    biggest = max(errors, key=lambda row: abs(float(row[field])))
    return {'signals': n, 'mae': fsum(abs(float(row[field])) for row in errors)/n,
            'rmse': sqrt(fsum(float(row[field])**2 for row in errors)/n),
            'max_abs': abs(float(biggest[field])),
            'max_signal': biggest.get('signal') or biggest.get('pair') or '未标注'}


def public_coupling_provenance(rows):
    """Keep evidence for each log, leaving its private location in comparison_status.json."""
    return [{key: row[key] for key in COUPLING_FIELDS} for row in rows]


def write_comparison_audit(destination, result, residuals, *, inputs=None, source='comparison'):
    """Write two sidecars from measured residuals and the actual comparison snapshot."""
    destination = Path(destination)
    grouped = defaultdict(list)
    for row in residuals:
        grouped[row['method'], row['candidate'], row['nucleus']].append(row)
    shifts = [dict(method=method, candidate=cid, nucleus=nucleus,
                   **_metrics(rows, 'residual_ppm'))
              for (method, cid, nucleus), rows in sorted(grouped.items())]

    coupling = destination/'module_exports/coupling'
    measured = defaultdict(list)
    for model, name in [('Bally', 'J_comparison_bally.csv'), ('DU4', 'DU4_comparison.csv')]:
        path = coupling/name
        if path.is_file():
            with path.open(encoding='utf-8-sig', newline='') as stream:
                for row in csv.DictReader(stream):
                    if row.get('status') != 'unpaired_for_sample' and row.get('error_hz') not in ('', None):
                        measured[model, row['candidate']].append(row)
    couplings = [dict(model=model, candidate=cid, **_metrics(rows, 'error_hz'))
                 for (model, cid), rows in sorted(measured.items())]
    noe = _read_json(destination/'module_exports/noe/noe_summary.json')
    audit = {'schema_version': 1, 'preview': PREVIEW, 'shifts': shifts,
             'shift_error_basis': 'descriptive_fit_to_current_sample',
             'j_status': 'measured_comparison' if couplings else 'not_evaluated',
             'j': couplings, 'noe_status': noe.get('experiment_status', 'not_evaluated')}
    atomic_text(destination/'comparison_evidence.json', json.dumps(audit, ensure_ascii=False, indent=2)+'\n')

    snapshots = {}
    if inputs is not None:
        inputs = Path(inputs)
        snapshots = {f.relative_to(inputs).as_posix(): digest(f)
                     for f in sorted(inputs.rglob('*')) if f.is_file()}
    final_mapping = destination/'assignment_snapshot.csv'
    dependencies = {}
    for name in ('rdkit', 'numpy', 'scipy', 'openpyxl'):
        try:
            dependencies[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            dependencies[name] = None
    artifacts = {f.name: digest(f) for f in sorted(destination.glob('method*_comparison_input.csv'))}
    for name in ('comparison_results.json', 'per_conformer_shielding.csv', 'weighted_shielding.csv',
                 'assignment_snapshot.csv', 'input_hydrogen_alignment.json', 'model_numbering.json',
                 'model_experiment.csv', 'model_assignments.csv', 'structure_ensembles.json',
                 'ch2_shift_audit.csv', 'ch2_numbering_crossings.csv'):
        f = destination/name
        if f.is_file():
            artifacts[name] = digest(f)
    manifest = {'schema_version': 1, 'preview': PREVIEW, 'source': source,
                'workflow_version': (ROOT/'VERSION').read_text(encoding='utf-8').strip(),
                'comparison_code_sha256': {name: digest(ROOT/name) for name in
                                           ('comparison_audit.py', 'experiment_batch.py', 'sample_analysis.py',
                                            'project_files.py', 'science_config.py', 'science_formats.py',
                                            'postprocess.py',
                                            'isomer_align.py', 'model_numbering.py', 'diagnostic_report.py',
                                            'report_structure3d.py', 'coupling.py', 'noe.py', 'dp5_single.py')},
                'python': platform.python_version(), 'dependencies': dependencies,
                'sample_input_sha256': snapshots, 'comparison_artifact_sha256': artifacts,
                'effective_assignment_sha256': digest(final_mapping) if final_mapping.is_file() else None,
                'protocol': {key: result.get(key) for key in
                             ('protocol', 'methods', 'solvent', 'nmr_settings', 'clustering',
                              'calibration_sha256', 'experiment_sha256', 'assignments_sha256')},
                'upstream_provenance': result.get('provenance', []),
                'coupling_provenance': public_coupling_provenance(
                    _read_json(coupling/'comparison_status.json').get('provenance', []))}
    atomic_text(destination/'reproducibility_manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2)+'\n')
