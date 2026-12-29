"""Check named PBS cases, observed outcomes and the platform contract in CI."""
import json
import os
from pathlib import Path
import sys
import unittest


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LINUX_ONLY = {
    "test_pbs_submission.SubmissionTest." + name: "requires Linux Bash, flock and GNU coreutils"
    for name in ("test_single_batch_omits_subset", "test_split_batches",
                 "test_foreign_job_never_reaches_site_python_or_queue",
                 "test_recover_from_second_qsub_rejection_using_workflow_ledger")
}
MODULES = {"test_pbs_guards", "test_pbs_submission", "test_pbs_qstat", "test_pbs_scheduler"}


def required():
    cases = (HERE / "pbs-required.txt").read_text("ascii").splitlines()
    if (not cases or len(cases) != len(set(cases)) or not LINUX_ONLY.keys() <= set(cases)
            or {name.partition(".")[0] for name in cases} != MODULES):
        raise ValueError("Missing or duplicate required PBS modules or cases")
    return set(cases)


def collect(suite):
    for case in suite:
        if isinstance(case, unittest.TestSuite):
            yield from collect(case)
        else:
            yield case.id()


def validate(names, successes, skips, platform):
    needed = required()
    seen = set(names)
    if not needed <= seen or len(seen) != len(names):
        raise ValueError("Missing or duplicate PBS tests: " + str(sorted(needed - seen)))
    if platform not in ("win32", "linux"):
        raise ValueError("Unreviewed platform")
    allowed = LINUX_ONLY if platform == "win32" else {}
    if (any(name not in allowed or allowed[name] != reason for name, reason in skips)
            or len(skips) != len(dict(skips))):
        raise ValueError("Unapproved PBS skip: " + str(skips))
    observed = successes + [name for name, _ in skips]
    if sorted(observed) != sorted(names):
        raise ValueError("PBS discovery and individual results disagree")


class Results(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = []

    def addSuccess(self, test):
        self.passed.append(test.id())
        super().addSuccess(test)


def main():
    if sys.flags.optimize or os.environ.get("PYTHONOPTIMIZE"):
        raise SystemExit("Optimization disables checks")
    sys.path.insert(0, str(ROOT))
    loader = unittest.TestLoader()
    suite = loader.discover(str(HERE), pattern="test_pbs*.py")
    names = list(collect(suite))
    if loader.errors or not required() <= set(names):
        raise SystemExit("Discovery failed: " + str(loader.errors or sorted(required() - set(names))))
    result = unittest.TextTestRunner(verbosity=2, resultclass=Results).run(suite)
    skips = [(test.id(), reason) for test, reason in result.skipped]
    print("PBS_RESULTS", json.dumps(dict(platform=sys.platform, passed=result.passed, skipped=skips)))
    if not result.wasSuccessful() or result.expectedFailures or result.unexpectedSuccesses:
        raise SystemExit("Failures including expected failures are forbidden")
    validate(names, result.passed, skips, sys.platform)


if __name__ == "__main__":
    main()
