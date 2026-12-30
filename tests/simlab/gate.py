"""Do not substitute discovery totals for full, reviewed test names."""
from hashlib import sha256
from pathlib import Path
import subprocess
import unittest

WIRE = "test_sim_transport"
LOCAL = ("test_sim_protocol", "test_sim_queue", "test_sim_nodes", "test_sim_supervisor")
CATALOG = '52f166bcd9b6fbd60108ea918f1c908ae08eacb4fe67f49abda79f2ac1d0be53'


def layer_for(paths):
    """Default to the isolated endpoint for all changes except pure documentation."""
    return 'commands' if paths and all(p.endswith('.md') for p in paths) else 'endpoint'


def changes(root):
    def names(*args):
        data = subprocess.check_output(['git', '--no-optional-locks', '-C', str(root), *args])
        return set(data.decode('utf8').rstrip('\0').split('\0')) - {''}
    return layer_for(names('diff', '--no-ext-diff', '--name-only', '--no-renames', '-z', 'HEAD^')
                     | names('ls-files', '--others', '--exclude-standard', '-z'))


def required(layer):
    if layer not in ('commands', 'endpoint', 'full'):
        raise ValueError("Unknown signoff scope")
    names = Path(__file__).with_name('required.txt').read_text('utf8').splitlines()
    expected = set(LOCAL) | {WIRE}
    if len(names) != len(set(names)) or {n.split('.')[0] for n in names} != expected:
        raise ValueError("Missing module or duplicate ID")
    if sha256(('\n'.join(names) + '\n').encode()).hexdigest() != CATALOG:
        raise ValueError("Simulation test inventory drift")
    return {n for n in names if layer != 'commands' or n.split('.')[0] != WIRE}


def ids(suite):
    for case in suite:
        if isinstance(case, unittest.TestSuite):
            yield from ids(case)
        else:
            yield case.id()


def discover(folder, layer):
    wanted = required(layer)
    modules = sorted({name.split('.')[0] for name in wanted})
    if {p.stem for p in folder.glob('test_sim_*.py')} != set(LOCAL) | {WIRE}:
        raise ValueError('Unreviewed simulation test module')
    suite = unittest.defaultTestLoader.loadTestsFromNames(modules)
    found = list(ids(suite))
    if sorted(found) != sorted(wanted):
        raise ValueError("Review changed test identities: " + str(sorted(set(found) ^ wanted)))
    return suite


class Observed(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.completed = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.completed.append(test.id())


def validate(result, layer, platform):
    wanted = required(layer)
    if platform != 'linux' and (platform != 'win32' or layer != 'commands'):
        raise ValueError("Untested platform or endpoint")
    allowed = {k for k in wanted if platform == 'win32' and k.startswith('test_sim_queue.ScriptQueueTests.')}
    skipped = [(test.id(), reason) for test, reason in result.skipped]
    if (not result.wasSuccessful() or result.expectedFailures or result.unexpectedSuccesses
            or result.testsRun != len(wanted) or sorted(result.completed) != sorted(wanted - allowed)
            or sorted(skipped) != sorted((k, 'requires Linux Bash') for k in allowed)):
        raise ValueError("Failed, missing or skipped simulation result")
    return dict(passed=sorted(result.completed), skipped=sorted(skipped))
