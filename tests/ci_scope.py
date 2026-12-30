"""Report full unittest IDs, their workflow groups and the isolated transport boundary."""
from collections import Counter
import csv
import fnmatch
import json
from pathlib import Path
import re
import sys
import unittest


TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent


def methods(suite):
    for case in suite:
        if isinstance(case, unittest.TestSuite):
            yield from methods(case)
        else:
            yield case


def inventory():
    if not __debug__:
        raise RuntimeError("Test checks require assertions")
    sys.path[:0] = [str(TESTS), str(ROOT)]
    workflow = (ROOT / ".github/workflows/v5-baseline.yml").read_text(encoding="utf-8")
    patterns = re.findall(r'python -m unittest discover -s tests -p "(test_.+?\.py)" -v', workflow)
    if "python tests/pbs_ci.py" not in workflow or "tests/run_simulation.py commands" not in workflow:
        raise ValueError("Missing offline suite")
    groups = {}
    for entry in sorted(TESTS.glob("test_*.py")):
        owners = [p for p in patterns + ["test_pbs*.py", "test_sim_*.py"] if fnmatch.fnmatchcase(entry.name, p)]
        if len(owners) != 1:
            raise ValueError(f"Missing or duplicate test group for {entry.name}")
        groups[entry.stem] = owners[0]
    if set(patterns) - set(groups.values()):
        raise ValueError("A workflow pattern no longer selects any module")
    loader = unittest.TestLoader()
    suite = loader.discover(str(TESTS), pattern="test_*.py")
    if loader.errors:
        raise ValueError(loader.errors)
    expected, separate, platform = {}, [], {}
    cases = list(methods(suite))
    # The architecture suite deliberately repeats each historical positive
    # and negative example. Count it once in scope, twice in execution logs.
    with (TESTS / "architecture/samples.csv").open(encoding="utf-8", newline="") as stream:
        replay = [row[k] for row in csv.DictReader(stream) for k in ("positive", "negative")]
    counts = Counter(case.id() for case in cases)
    if counts != Counter(counts.keys()) + Counter(replay):
        raise ValueError("Duplicate test IDs differ from the compatibility examples")
    for case in cases:
        name = case.id()
        module = name.partition(".")[0]
        if module == "test_sim_transport":
            separate.append(name)
            continue
        expected[name] = groups[module]
        for part in (case, getattr(case, case._testMethodName)):
            if getattr(part, "__unittest_skip__", False):
                platform[name] = part.__unittest_skip_why__
            if getattr(part, "__unittest_expecting_failure__", False):
                raise ValueError(f"Unexpected failure exemption for {name}")
    if not expected or not separate:
        raise ValueError("Empty discovery or missing isolated transport")
    return dict(system=sys.platform, required=expected, platform_skips=platform,
                compatibility_replay=replay, isolated_linux=separate)


if __name__ == "__main__":
    print(json.dumps(inventory(), ensure_ascii=False, sort_keys=True, indent=2))
