"""S05 negative controls. No external connection or installation."""
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cluster_config
from simlab import gate, oracle, queue, release, supervisor
from test_pbs_submission import site_config


class Checks(unittest.TestCase):
    def test_layer_selection_and_untrusted_catalog(self):
        self.assertEqual(gate.layer_for({'docs/sim-queue.md'}), 'commands')
        for path in ('pbs_scheduler.py', 'runtime_files.py', 'report_store.py', 'tests/simlab/transport.py'):
            self.assertEqual(gate.layer_for({'README.md', path}), 'endpoint')
        names = gate.required('full')
        with patch.object(Path, 'read_text', return_value='\n'.join(sorted(names)[1:])):
            with self.assertRaisesRegex(ValueError, 'inventory drift'):
                gate.required('commands')

    def test_catalog_cannot_silently_shrink(self):
        with patch.object(Path, 'read_text', return_value='test_sim_queue.Example.test_only\n'):
            with self.assertRaisesRegex(ValueError, 'Missing module'):
                gate.required('commands')
        names = gate.required('commands')
        self.assertTrue(names < gate.required('full'))
        self.assertFalse(any(k.startswith("test_sim_transport.") for k in names))

    def test_skip_bad_reason_and_duplicate(self):
        result = gate.Observed(io.StringIO(), True, 0)
        names = sorted(gate.required('commands'))
        result.testsRun = len(names)
        result.completed = names[:]
        gate.validate(result, 'commands', 'linux')
        result.completed[-1] = result.completed[0]
        with self.assertRaises(ValueError):
            gate.validate(result, 'commands', 'linux')
        result.completed = names[:-1]
        result.skipped = [(self, None)]
        with self.assertRaises(ValueError):
            gate.validate(result, 'commands', 'linux')
        with self.assertRaises(ValueError):
            gate.validate(result, 'full', 'win32')

    def test_ownership_conflict_leaves_unknown_entry(self):
        with self.assertRaisesRegex(RuntimeError, "retained"):
            with supervisor.owned() as root:
                sample = root / "evidence"
                sample.write_bytes(b"immutable")
        self.assertEqual(sample.read_bytes(), b"immutable")
        sample.unlink()
        root.rmdir()

    def test_interruption_retains_trace_only(self):
        trial = supervisor.interruption()
        self.assertTrue(trial["clean"])
        self.assertEqual(trial["retained"]["accepted"][0]["candidates"], ["control"])

    def test_injected_boundary_observations(self):
        evidence = {}
        root = Path.cwd()
        for line in ('execve("/usr/bin/qsub", [], [])', 'execve("/bin/orca", [], [])',
                     'execveat(123, "unlisted", [], [])', 'execve("qstat", [], [])',
                     'connect(7, {sa_family=AF_INET, sin_addr=inet_addr("192.0.2.1")}, 16)',
                     'bind(6, {sa_family=AF_INET, sin_addr=inet_addr("0.0.0.0")}, 16)'):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, 'Unexpected|Non-test'):
                supervisor.monitor([line], root, 'full', evidence)
        with self.assertRaisesRegex(ValueError, 'Missing process'):
            supervisor.monitor([], root, 'full', evidence)

    def test_journal_and_display_have_distinct_checks(self):
        rows = [oracle.batch(1, 1, ['C', 'D'], 'unknown')]
        view = dict(journal=rows, display=[['request-1', 1, ['C', 'D'], '待核实', None]])
        oracle.check_view(view, rows, "test")
        for key in view:
            changed = deepcopy(view)
            changed[key][0][3] = 'accepted'
            with self.assertRaisesRegex(oracle.Difference, key):
                oracle.check_view(changed, rows, "test")

    def test_independent_queue_detects_extra_and_wrong_subject(self):
        traces = queue.replay()
        oracle.check_scheduler(traces)
        for key in ('job_id', 'site', 'user', 'queue', 'candidates'):
            changed = deepcopy(traces)
            changed['SIM-11']['accepted'][0][key] = 'different'
            with self.assertRaises(oracle.Difference):
                oracle.check_scheduler(changed)
        traces['SIM-12']['accepted'].append(traces['SIM-12']['accepted'][0])
        with self.assertRaisesRegex(oracle.Difference, 'admissions'):
            oracle.check_scheduler(traces)

    def test_manifests_are_measured_and_mutations_rejected(self):
        outcome = release.replay()
        self.assertEqual(set(outcome['rejections']), {'address', 'key', 'marker', 'queue', 'config'})
        self.assertEqual(set(outcome['packages']), set(release.ROLES))

    def test_all_config_locations_exclude_temporary_stations(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / 'cluster.json'
            for folder in (root / 'confonmr-sim-host', root / 'tests/simlab'):
                for key in ('python', 'projects_root', 'scratch_root', 'resource_bundle', 'software',
                            'path_prepend', 'ld_library_path_prepend', 'modules'):
                    site = site_config(root)
                    if key == 'software':
                        site[key]['openmpi'] = str(folder)
                    elif isinstance(site[key], list):
                        site[key].append(str(folder))
                    else:
                        site[key] = str(folder)
                    file.write_text(json.dumps(site), encoding='utf8')
                    with self.subTest(key=key), self.assertRaisesRegex(ValueError, '模拟测试目录'):
                        cluster_config.load_site(file)
