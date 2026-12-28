"""Inspect a local Auto-ConfoNMR site without starting a project or submitting jobs."""
import argparse
from datetime import datetime, timezone
import json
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


def diagnose(site, task='model', *, modules=None, timeout=10):
    site = personal_site.validate_site(site)
    report = Report()
    python = site['python']
    if report.check('python', 'Select an executable Python 3 interpreter.',
                    probes.python_info, python, timeout):
        report.check('rdkit', 'Check RDKit and its native bindings in the selected Python.',
                     probes.package_info, python, 'rdkit', timeout)
    report.check('loopback', 'Allow local loopback sockets.', probes.model_environment)
    if 'work_root' not in site:
        report.check('work_root', 'Select a writable directory.', probes.writable, Path.cwd())
    for key in ('work_root', 'scratch_root'):
        if key in site:
            report.check(key, 'Select a writable directory.', probes.writable, site[key])
    return report.finish(task, site, modules)


def select_site(args):
    if args.site:
        if args.python or any(getattr(args, k) for k in TOOLS):
            raise ValueError('Use a saved site or explicit settings, not both')
        return personal_site.load_site(args.site)
    return dict(schema_version=1, id=args.save or 'current', kind='local',
                python=args.python or sys.executable,
                software={k: getattr(args, k) for k in TOOLS if getattr(args, k)})


TOOLS = ('orca', 'openmpi', 'crest', 'obabel', 'xtb', 'isostat', 'shermo')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--pbs', metavar='CLUSTER_JSON', help='validate the legacy PBS configuration only')
    source.add_argument('--site', metavar='ID', help='use a saved personal site')
    source.add_argument('--save', metavar='ID', help='explicitly save local settings for later reuse')
    parser.add_argument('--python', metavar='PATH')
    for name in TOOLS:
        parser.add_argument('--' + name, metavar='PATH')
    args = parser.parse_args()
    try:
        if '' in vars(args).values():
            raise ValueError('Empty selections are not allowed')
        if args.pbs is not None:
            from cluster_config import load_site
            if not args.pbs or args.python or any(getattr(args, k) for k in TOOLS):
                raise ValueError('Supply only a PBS configuration path')
            load_site(args.pbs)
            result = dict(schema_version=1, task='pbs', status='configured')
        else:
            site = select_site(args)
            result = diagnose(site)
            if args.save:
                result['saved'] = str(personal_site.save_site(site, confirmed=True))
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        result = dict(schema_version=1, status='blocked', error=str(exc),
                      task='pbs' if args.pbs is not None else 'model')
        if args.site:
            result['fallback'] = 'export_only'
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(result['status'] == 'blocked')


if __name__ == '__main__':
    sys.exit(main())
