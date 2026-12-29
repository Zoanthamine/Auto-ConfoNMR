"""B18. Prove that the guards reject false green results."""
import subprocess
import sys
import unittest
from unittest.mock import patch

import cluster_config
import pbs_ci
import pbs_scheduler
import test_pbs_guards
import test_pbs_submission


class CheckGate(unittest.TestCase):
    def test_empty_discovery_one_missing_module_one_missing_case_and_duplicates(self):
        names = sorted(pbs_ci.required())
        for group in [[], names[1:], names + names[:1],
                      *[[n for n in names if not n.startswith(m + ".")] for m in pbs_ci.MODULES]]:
            with self.subTest(size=len(group)), self.assertRaisesRegex(ValueError, "Missing or duplicate"):
                pbs_ci.validate(group, group, [], "linux")
        pbs_ci.validate(names + ["future.extra"], names + ["future.extra"], [], "linux")

    def test_platform_skips_expected_failures_and_missing_results(self):
        names = sorted(pbs_ci.required())
        skipped = list(pbs_ci.LINUX_ONLY.items())
        rest = sorted(set(names) - pbs_ci.LINUX_ONLY.keys())
        pbs_ci.validate(names, rest, skipped, "win32")
        with self.assertRaisesRegex(ValueError, "skip"):
            pbs_ci.validate(names, rest, skipped, "linux")
        with self.assertRaisesRegex(ValueError, "skip"):
            pbs_ci.validate(names, rest, [(skipped[0][0], "unexpected")], "win32")
        for platform in ("linux", "win32"):
            with self.assertRaisesRegex(ValueError, "skip"):
                pbs_ci.validate(names, sorted(set(names) - {rest[0]}), [(rest[0], None)], platform)
        for name in names:
            if ".test_mixed_qstat_error_must_" in name:
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "results disagree"):
                    pbs_ci.validate(names, sorted(set(names) - {name}), [], "linux")

    def test_optimization_aborts_before_discovery(self):
        process = subprocess.run([sys.executable, "-OB", pbs_ci.__file__],
                                 capture_output=True, text=True, timeout=20)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("Optimization disables", process.stderr)

    def killed(self, case, module, name, replacement):
        def run():
            result = unittest.TestResult()
            case.run(result)
            return result
        # A failure in setup, an import error or an exception of the wrong type
        # is not a successful mutation test.
        original = run()
        self.assertEqual(len(original.errors) + len(original.failures) + len(original.skipped), 0)
        case = type(case)(case._testMethodName)
        with patch.object(module, name, replacement):
            mutated = run()
        self.assertFalse(mutated.errors, mutated.errors)
        self.assertTrue(mutated.failures)

    def test_wrong_site_error_is_detected(self):
        load = cluster_config.load_site
        def unrelated(*args, **kwargs):
            try:
                return load(*args, **kwargs)
            except ValueError:
                raise ValueError("unrelated failure") from None
        self.killed(test_pbs_submission.SiteValidationTest("test_reject_queue_and_memory_overrides"),
                    cluster_config, "load_site", unrelated)

    def test_skipped_and_misdirected_queries_are_detected(self):
        guard = pbs_scheduler.guard
        def altered(project):
            with patch.object(pbs_scheduler.getpass, "getuser", return_value="another-user"):
                return guard(project)
        for mutation in (altered, lambda project: None):
            with self.subTest(mutation=mutation.__name__):
                self.killed(test_pbs_guards.QueueGuardTests("test_confirmed_finished_job_clears_queue_guard"),
                            pbs_scheduler, "guard", mutation)

    def test_restoring_both_mixed_error_regressions_is_detected(self):
        from pbs_qstat import JobState
        import pbs_qstat
        with patch.object(pbs_qstat, "classify_job", return_value=JobState.MISSING):
            for name, typ in [("block_resubmission", test_pbs_guards.MixedSubmissionTests),
                              ("leave_runtime_state_unknown", test_pbs_guards.MixedRuntimeStateTests)]:
                case = typ("test_mixed_qstat_error_must_" + name)
                result = case.run()
                self.assertEqual(result.errors, [])
                self.assertEqual(len(result.failures), 1)
