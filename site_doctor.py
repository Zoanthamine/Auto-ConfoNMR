"""Inspect a local Auto-ConfoNMR site without starting a project or submitting jobs."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

import personal_site
import site_probes as probes


class Report:
    def __init__(self):
        self.items = {}

    def check(self, key, hint, probe, *args, **kwargs):
        start = time.monotonic()
        try:
            result = dict(status='ok', **probe(*args, **kwargs))
        except subprocess.TimeoutExpired:
            result = dict(status='timeout', detail='Probe timed out')
        except (OSError, ValueError, RuntimeError) as exc:
            result = dict(status=getattr(exc, 'status', 'failed'), detail=str(exc))
        result['fingerprint'] = probes.fingerprint(result)
        if result['status'] != 'ok':
            result['hint'] = hint
        result['seconds'] = round(time.monotonic() - start, 4)
        self.items[key] = result
        return result['status'] == 'ok'

    def finish(self, task, site, modules):
        ok = all(v['status'] == 'ok' for v in self.items.values())
        identity = [1, task, site['id'], platform.system(), platform.machine(), modules,
                    {k: v['fingerprint'] for k, v in self.items.items()}]
        status = ('ready' if task == 'model' else 'unverified') if ok else 'blocked'
        return dict(schema_version=1, task=task, site=site['id'], status=status,
                    checked_at=datetime.now(timezone.utc).isoformat(),
                    fingerprint=probes.fingerprint(identity), items=self.items)


TASKS = ('model', 'quick', 'quick-xyz', 'refine', 'refine-xyz', 'water')
RESOURCES = Path(__file__).resolve().parent/'resources'
REGISTRY = RESOURCES.parent/'profiles/v5_orca7/v5_registry.json'
TOOLS = ('orca', 'openmpi', 'crest', 'obabel', 'xtb', 'isostat', 'shermo')
SETTINGS = ('python', 'mpi_version', 'cpu_flag', 'work_root', 'scratch_root', 'xtb_data')


def task_needs(task, modules, *, with_sdf=False, project_report=False):
    """Profiles are capability queries. Scientific job validation stays in nmrflow."""
    if task not in TASKS:
        raise ValueError('Unknown task')
    if with_sdf and not task.endswith('-xyz'):
        raise ValueError('Select an XYZ task for a companion SDF')
    if project_report and task in ('model', 'water'):
        raise ValueError('Project reports require a conformer or NMR task')
    if task not in ('refine', 'refine-xyz') and modules:
        raise ValueError('Choose optional modules only for refinement')
    if task == 'model':
        return dict(packages=('rdkit',), tools=(), templates=())
    if task == 'water':
        return dict(packages=(), tools=('orca', 'openmpi'), templates=())
    modules = dict(modules or {})
    base = modules.pop('base', 'nmr')
    if base not in ('nmr', 'conformers'):
        raise ValueError('Invalid refinement base')
    methods = modules.get('ecd_methods', [])
    if (set(modules) - {'ecd', 'ecd_methods', 'coupling', 'spectra', 'noe'}
            or any(type(v) is not bool for k, v in modules.items() if k != 'ecd_methods')
            or ('ecd_methods' in modules and
                (not modules.get('ecd') or not isinstance(methods, list) or not methods
                 or any(m not in ('01', '02', '03') for m in methods) or len(set(methods)) != len(methods)))):
        raise ValueError('Invalid module selection')
    from module_options import options
    from task_requirements import requirements
    if task.startswith('quick'):
        modules.update(base='conformers', conformer_weight='gfn2_energy')
    else:
        modules['base'] = base
    sampling = not task.endswith('-xyz')
    return requirements(options({'modules': modules}), sampling=sampling,
                        authoritative=sampling or with_sdf, project_report=project_report)


def parallel_checks(report, site, timeout):
    sw = site['software']
    if sys.platform != 'linux':
        report.check('platform', 'Check on the selected Linux host.', linux_only)
        return
    report.check('cpu', 'Check the CPU requirement of this distribution.',
                 probes.processor, site.get('cpu_flag'))
    if not all(sw.get(k) for k in ('orca', 'openmpi')):
        return
    mpi = Path(sw['openmpi'])
    launcher = mpi/'bin/mpirun'
    worker = Path(sw['orca']).parent/'orca_leanscf_mpi'
    if not report.check('environment', 'Use paths without search separators.', probes.orca_paths, sw):
        return
    env = probes.orca_environment(sw)
    if report.items['openmpi']['status'] == 'ok':
        report.check('mpi_version', 'Select the matching Open MPI distribution.', probes.mpi_info,
                     str(launcher), site.get('mpi_version'), env, timeout)
    if report.items['orca']['status'] == 'ok':
        report.check('orca_libraries', 'Check shared driver libraries.', probes.linked_info,
                     sw['orca'], mpi, env, timeout, False)
        if report.check('orca_leanscf_mpi', 'Check shared ORCA 7 workers.', probes.file_info,
                        worker, executable=True, timeout=timeout):
            report.check('mpi_libraries', 'Check the worker and its resolved MPI libraries.',
                         probes.linked_info, str(worker), mpi, env, timeout, True)


def linux_only():
    raise probes.Problem('unsupported', 'The local ORCA probe requires Linux')


def diagnose(site, task='model', *, modules=None, timeout=10, with_sdf=False, project_report=False):
    if type(timeout) not in (float, int) or not 0 < timeout <= 120:
        raise ValueError('Probe timeout must be in (0, 120] seconds')
    site = personal_site.validate_site(site)
    needed = task_needs(task, modules, with_sdf=with_sdf, project_report=project_report)
    report = Report()
    if task != 'water':
        report.check('registry', 'Restore the V5 registry.', probes.registry_info, REGISTRY, timeout)
    python = site['python']
    if report.check('python', 'Select an executable Python 3 interpreter.',
                    probes.python_info, python, timeout):
        for name in needed['packages']:
            report.check(name, 'Check the package and native bindings in the selected Python.',
                         probes.package_info, python, name, timeout, studio=task == 'model',
                         alignment=needed.get('alignment', False))
    if task == 'model':
        report.check('version_file', 'Restore VERSION.', probes.file_info, RESOURCES.parent/'VERSION',
                     timeout=timeout)
        report.check('loopback', 'Allow local loopback sockets.', probes.model_environment)
    report.check('work_root', 'Select a writable directory.', probes.writable,
                 site.get('work_root', Path.cwd()))
    if task != 'model' and 'scratch_root' in site:
        report.check('scratch_root', 'Select writable scratch space.', probes.writable, site['scratch_root'])
    sw = site['software']
    tools = list(needed['tools'])
    if 'crest' in tools and 'xtb' in sw:
        tools.append('xtb')
        data = site.get('xtb_data')
        report.check('xtb_data', 'Select the xTB parameter directory.', probes.file_info,
                     Path(data)/'param_gfn2-xtb.txt' if data else None, timeout=timeout)
    for name in tools:
        path = sw.get(name)
        if name == 'openmpi' and path:
            path = Path(path)/'bin/mpirun'
        report.check(name, 'Select a trusted executable by absolute path.', probes.file_info,
                     path, executable=True, timeout=timeout)
    if 'openmpi' in tools:
        parallel_checks(report, site, timeout)
    for name in needed['templates']:
        report.check(name, 'Restore the workflow resource.', probes.file_info,
                     RESOURCES/name, timeout=timeout)
    return report.finish(task, site, {'modules': modules or {}, 'with_sdf': with_sdf,
                                      'project_report': project_report})


LIGHT_TASKS = ("model", "quick", "refine", "refine-xyz")
_SOURCES = {
    "profile": {*TOOLS, "python", "xtb_data", "work_root", "scratch_root"},
    "runtime": {"rdkit", "numpy", "openpyxl", "matplotlib", "orca_libraries", "mpi_libraries",
                "orca_leanscf_mpi", "mpi_version", "environment"},
    "system": {"platform", "cpu", "loopback"},
    "installation": {"registry", "version_file", "03_orca_opt_tem1.inp", "03_orca_opt_tem2.inp",
                     "04_orca_freq_tem.inp", "05_tem.inp", "shermo_settings.ini"},
}
ITEM_SOURCES = {key: source for source, keys in _SOURCES.items() for key in keys}
ITEM_STATUSES = {"ok", "failed", "timeout", "missing", "unsupported", "invalid", "not_executable",
                 "version_mismatch", "import_error", "not_writable", "unsupported_cpu",
                 "missing_library", "library_mismatch"}


def _probe_scope(site):
    """Distinguish a replaced directory from a stable pathname without exposing either."""
    identity = {"uid": os.geteuid() if os.name == "posix" else None}
    for key in ("work_root", "scratch_root"):
        if key not in site:
            continue
        try:
            info = Path(site[key]).stat()
            identity[key] = [info.st_dev, info.st_ino, info.st_uid, info.st_mode]
        except OSError:
            identity[key] = None  # Keep missing roots visible in the doctor report.
    return identity


def inspect_task(site, task):
    """Project a local diagnostic into closed status codes. No paths, stderr or water runs."""
    if task not in LIGHT_TASKS:
        raise ValueError("Unknown discovery purpose")
    scope = _probe_scope(site)
    report = diagnose(site, task, with_sdf=task == "refine-xyz", project_report=task != "model")
    if _probe_scope(site) != scope:
        raise ValueError("Changed principal or root during discovery")
    items = {k: v["status"] for k, v in report["items"].items()}
    if not items.keys() <= ITEM_SOURCES.keys() or not set(items.values()) <= ITEM_STATUSES:
        raise ValueError("Unknown diagnostic item")
    status = report["status"]
    if any(v != "ok" for v in items.values()):
        status = "blocked"
    if status == "ready" and (task != "model" or not {
            "python", "registry", "version_file", "loopback", "rdkit", "work_root"} <= items.keys()):
        status = "unverified"
    return dict(task=task, items=items, status=status, sources={k: ITEM_SOURCES[k] for k in items},
                fingerprint=probes.fingerprint([1, task, site, scope, report["fingerprint"]]))


def select_site(args, settings):
    if args.site:
        if settings:
            raise ValueError('Choose either a saved site or explicit settings')
        return personal_site.load_site(args.site)
    software = {k: settings.pop(k) for k in TOOLS if k in settings}
    return dict(schema_version=1, id=args.save or 'current', kind='local',
                python=settings.pop('python', sys.executable), software=software, **settings)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('task', choices=TASKS, nargs='?', default='model')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--pbs', metavar='CLUSTER_JSON', help='validate the legacy PBS configuration only')
    source.add_argument('--site', metavar='ID', help='use a saved personal site')
    source.add_argument('--save', metavar='ID', help='explicitly save local settings for later reuse')
    for name in TOOLS + SETTINGS:
        parser.add_argument('--' + name.replace('_', '-'))
    parser.add_argument('--ecd', nargs='+', choices=['01', '02', '03'])
    parser.add_argument('--coupling', action='store_true')
    parser.add_argument('--conformers-only', action='store_true', help='free energy without NMR')
    parser.add_argument('--with-sdf', action='store_true', help='authoritative SDF alongside XYZ')
    parser.add_argument('--project-report', action='store_true', help='include project report dependencies')
    parser.add_argument('--timeout', type=float, default=10, help='seconds per probe')
    parser.add_argument('--confirm-smoke', metavar='NEW_DIRECTORY',
                        help='water only: explicitly run 1, 2 and 4 process single points')
    args = parser.parse_args()
    try:
        if '' in vars(args).values():
            raise ValueError('Empty selections are not allowed')
        if args.confirm_smoke and (args.task != 'water' or args.save or args.pbs):
            raise ValueError('Confirm the water task separately from saving or PBS checks')
        settings = {k: getattr(args, k) for k in TOOLS + SETTINGS if getattr(args, k)}
        modules = dict(ecd=True, ecd_methods=args.ecd) if args.ecd else {}
        if args.coupling:
            modules['coupling'] = True
        if args.conformers_only:
            modules['base'] = 'conformers'
        if args.pbs is not None:
            from cluster_config import load_site
            if args.task != 'model' or settings or modules or args.with_sdf or args.project_report:
                raise ValueError('Supply only a PBS configuration path')
            load_site(args.pbs)
            result = dict(schema_version=1, task='pbs', status='configured')
        else:
            site = select_site(args, settings)
            result = diagnose(site, args.task, modules=modules, timeout=args.timeout,
                              with_sdf=args.with_sdf, project_report=args.project_report)
            if args.save:
                result['saved'] = str(personal_site.save_site(site, confirmed=True))
            if args.confirm_smoke and result['status'] == 'unverified':
                from orca_smoke import run_water
                software = site['software']
                try:
                    result['smoke'] = run_water(software['orca'], args.confirm_smoke,
                                                env=probes.orca_environment(software), confirmed=True)
                    result['status'] = 'verified'
                except ValueError as exc:
                    result.update(status='blocked', error=str(exc))
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        result = dict(schema_version=1, status='blocked', error=str(exc),
                      task='pbs' if args.pbs is not None else args.task)
        if args.site:
            result['fallback'] = 'export_only'
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(result['status'] == 'blocked')


if __name__ == '__main__':
    sys.exit(main())
