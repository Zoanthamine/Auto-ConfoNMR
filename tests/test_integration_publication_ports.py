"""Application ports and the legacy adapters, with synthetic candidate files only."""
from contextlib import nullcontext, redirect_stdout
from dataclasses import replace
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import managed_publication
from managed_contract import Conflict
import module_options
import postprocess
import publication_case
import report_evidence
import sample_analysis
from test_gaussian_disabled import make_project


def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected external operation")


class ReportPorts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(redirect_stdout(io.StringIO()))
        self.project, self.cfg, self.out, _, _ = make_project(self.root)
        self.enterContext(patch("nmrflow.command", forbidden))
        self.enterContext(patch("subprocess.Popen", forbidden))
        self.enterContext(patch("dp5_single._external_score", forbidden))

    def test_prediction_with_memory_commit_and_no_publisher_imports(self):
        recorded = {c["id"]: dict(artifacts="1"*64, input_sha256="2"*64, manifest="3"*64)
                    for c in self.cfg["candidates"]}
        clock = []

        def commit(project, snapshot, render):
            first = snapshot()
            result = render(self.root / "stage", self.root / "final", first["samples"])
            self.assertEqual(first, snapshot())
            return result

        ports = publication_case.PublicationPorts(
            job=lambda project: self.cfg, dependencies=lambda *args: recorded, complete=forbidden,
            verify_runtime=lambda project: clock.append(project), resources=dict,
            render=lambda project, cfg, stage, final, samples: samples,
            commit=commit, views=lambda project, cfg, data, **kwargs: data)
        args = dict(prediction=True, read_settings=lambda project: (None, self.cfg, {}),
                    publication_lock=lambda *a, **kw: nullcontext({}))
        blocked = dict.fromkeys(("runtime_files", "report_publication", "report_store",
                                 "project_views", "experiment_batch", "dp5_single", "nmrflow"))
        with patch.dict(sys.modules, blocked):
            result = publication_case.publish(ports, self.project, "pbs", **args)
            self.assertEqual(clock, [self.project, self.project])
            self.assertEqual(result, report_evidence.plan(self.project, self.cfg, {}, prediction=True))
            bad = replace(ports, dependencies=lambda *args: {}, render=forbidden)
            with self.assertRaisesRegex(ValueError, "Incomplete publication"):
                publication_case.publish(bad, self.project, "pbs", **args)
        self.assertFalse((self.project / "results/latest.json").exists())

    def test_scoring_callback_runs_only_for_requested_postprocessing(self):
        # The production ORCA7 guard still refuses the retired profile.
        legacy = dict(self.cfg, modules=dict(self.cfg["modules"], dp5=True))
        with self.assertRaisesRegex(ValueError, "lack matching ORCA7"):
            module_options.validate(legacy)
        calls = []

        def score(folder, process_dir, candidates, *, independent_assignments):
            self.assertTrue((folder / "comparison_results.json").is_file())
            self.assertEqual(process_dir, self.out)
            calls.append((list(candidates), independent_assignments))

        with patch.dict(sys.modules, dp5_single=None, report_store=None, project_views=None):
            postprocess.export(legacy, self.out, self.project, score_dp5=score)
            postprocess.export(legacy, self.out, self.project, run_dp5=False, score_dp5=forbidden)
            with self.assertRaisesRegex(ValueError, "without a scoring adapter"):
                postprocess.export(legacy, self.out, self.project, destination=self.root / "unbound")
        self.assertEqual(calls, [(["A", "B"], True)])
        self.assertFalse((self.root / "unbound").exists())

    def test_legacy_adapters_supply_scorer_and_preserve_reader_identity(self):
        import dp5_single
        import experiment_batch
        import project_files
        import project_views
        import report_index
        import report_publication
        import report_store
        import workflow_execution

        self.assertIs(experiment_batch.read_table, project_files.read_table)
        self.assertIs(experiment_batch.discover, sample_analysis.discover)
        self.assertIs(project_views.atomic_text, project_files.atomic_text)
        self.assertIs(report_store.latest, report_index.latest)
        with patch("sample_analysis.render_comparison") as compare:
            experiment_batch.render_comparison(*([None] * 8))
            self.assertIs(compare.call_args.kwargs["score_dp5"], dp5_single.auto_score)
        with patch("report_publication.render_samples") as render:
            report_publication._render(*([None] * 5))
            self.assertIs(render.call_args.kwargs["score_dp5"], dp5_single.auto_score)
        with patch("nmrflow._export_results") as export:
            workflow_execution.export(self.cfg, self.project)
            export.assert_called_once_with(self.cfg, self.out, self.project, run_dp5=True,
                                           score_dp5=dp5_single.auto_score)


class ManagedGate(unittest.TestCase):
    def test_concurrent_change_and_missing_candidate_fail_before_native_lock(self):
        ports = managed_publication.ManagedPorts(
            claims=lambda project: nullcontext(), current=lambda root: "updated",
            assess=forbidden, inventory=forbidden, digest=forbidden, publish=forbidden)
        with self.assertRaises(Conflict):
            managed_publication.publish_local(ports, "P", Path("P"), site={}, expected_version=None)
        partial = dict(state="succeeded", verified=["A"], candidates={"A": {}, "B": {}})
        ports = replace(ports, assess=lambda **kw: partial)
        with self.assertRaisesRegex(ValueError, "Every frozen candidate"):
            managed_publication.publish_local(ports, "P", Path("P"), site={}, expected_version="updated")
