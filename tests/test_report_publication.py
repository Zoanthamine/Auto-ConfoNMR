"""T27. Exercise the public boundaries, including the actual PBS final callback."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

import nmrflow
import project_console as console
from test_gaussian_disabled import make_project
from test_recovery_flow import FlowCase


@contextmanager
def transient_sharing_conflicts(*modules):
    """Deny the first promotion of each requested output on every test platform."""
    rename = Path.rename
    blocked = set()

    def share_violation(source, target):
        name = Path(target).name
        if name in modules and source.name.startswith(f".{name}_pending_") and name not in blocked:
            blocked.add(name)
            raise PermissionError("transient Windows sharing conflict")
        return rename(source, target)

    with patch("science_runtime.os", wraps=os) as platform, patch.object(Path, "rename", share_violation):
        platform.name = "nt"
        yield blocked


class WindowsPublicationTests(unittest.TestCase):
    def test_ecd_share_violation(self):
        import test_ecd_v5
        with tempfile.TemporaryDirectory() as tmp, transient_sharing_conflicts("ecd") as blocked:
            test_ecd_v5.check(Path(tmp))
        self.assertEqual(blocked, {"ecd"})

    def test_no_overwrite_or_unbounded_retry(self):
        from unittest.mock import Mock
        from science_runtime import publish_directory
        for exists, attempts in [(True, 1), (False, 6)]:
            source, target = Mock(), Mock()
            source.rename.side_effect = PermissionError("locked")
            target.exists.return_value = exists
            with patch("science_runtime.os") as platform, patch("science_runtime.time.sleep"):
                platform.name = "nt"
                self.assertRaises(PermissionError, publish_directory, source, target)
            self.assertEqual(source.rename.call_count, attempts)
            source.replace.assert_not_called()


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project, self.cfg, self.out, self.log, _ = make_project(root)
        self.pointer = self.project / "results/latest.json"
        self.enterContext(patch("nmrflow.command", side_effect=AssertionError("new computation")))
        self.enterContext(patch("project_console.queue_guard", side_effect=AssertionError("queue")))

    def callback(self):
        return console.automatic_post(self.project, self.cfg, self.out)

    def latest(self):
        data = json.loads(self.pointer.read_bytes())
        folder = self.pointer.parent / data["version"]
        path = folder / "manifest.json"
        self.assertEqual(data["manifest_sha256"], nmrflow.digest(path))
        manifest = json.loads(path.read_bytes())
        self.assertEqual(data["input_sha256"], manifest["input_sha256"])
        files = {p.relative_to(folder).as_posix(): dict(size=p.stat().st_size, sha256=nmrflow.digest(p))
                 for p in folder.rglob("*") if p != path and p.is_file()}
        self.assertEqual(manifest["files"], files)
        report = folder / manifest["samples"][0]["report"]
        self.assertTrue(report.is_file())
        return data, manifest, report

    def test_callback_repairs_deleted_report(self):
        self.callback()
        marker = self.out / "automatic_postprocess.json"
        result = json.loads(marker.read_bytes())["result"]
        report = self.project / result["samples"][0]["result"] / "诊断报告.html"
        report.unlink()
        with transient_sharing_conflicts("conformers", "coupling") as blocked:
            self.callback()
        self.assertEqual(blocked, {"conformers", "coupling"})
        new = json.loads(marker.read_bytes())["result"]
        replacement = self.project / new["samples"][0]["result"] / "诊断报告.html"
        self.assertTrue(replacement.is_file(), "cache hit on deleted report")
        self.assertNotEqual(replacement, report)
        self.latest()

    def test_callback_waits_for_entire_job(self):
        (self.out / "B/state.json").unlink()
        self.callback()
        self.assertFalse(self.pointer.exists())
        from report_publication import publish_pbs
        with self.assertRaises(ValueError):
            publish_pbs(self.project, dict(self.cfg, candidates=self.cfg["candidates"][:1]))
        self.assertFalse(self.pointer.exists())

    def test_open_latest_pointer_preserves_previous_publication(self):
        # A real open reader blocks replacement on Windows and keeps its old file on POSIX.
        from report_publication import publish_pbs
        import science_runtime

        publish_pbs(self.project, self.cfg)
        previous, _, report = self.latest()
        digest = nmrflow.digest(report)
        with self.pointer.open("rb") as reader, patch.object(science_runtime, "time", wraps=time) as clock:
            if os.name == "nt":
                # Only the delay is replaced. Path.replace must fail on the actual open file.
                clock.sleep.return_value = None
                with self.assertRaises(PermissionError):
                    publish_pbs(self.project, self.cfg, prediction=True)
                self.assertEqual(clock.sleep.call_count, 5)
                self.assertEqual(self.latest()[0], previous)
                status = self.pointer.parent / "publication_status.json"
                self.assertEqual(json.loads(status.read_bytes())["state"], "retry_required")
                clock.sleep.reset_mock()
                clock.sleep.side_effect = lambda delay: reader.close()
            update = publish_pbs(self.project, self.cfg, prediction=True)
            if os.name == "nt":
                clock.sleep.assert_called_once_with(.05)
                self.assertTrue(reader.closed)
            else:
                clock.sleep.assert_not_called()
                self.assertEqual(json.loads(reader.read()), previous)
        self.assertEqual(self.latest()[0]["version"], update["version"])
        self.assertNotEqual(update["version"], previous["version"])
        self.assertEqual(nmrflow.digest(report), digest)

    def test_single_candidate_project_can_publish(self):
        from report_publication import publish_pbs
        # A separate synthetic one-candidate identity throughout, not a run selection.
        job = self.project / "job.json"
        cfg = json.loads(job.read_bytes())
        cfg["candidates"] = cfg["candidates"][:1]
        nmrflow.save(job, cfg)
        cfg = nmrflow.resolve_calculation_paths(cfg, self.project)
        manifest = self.out / "A/conformers.json"
        nmrflow.save(manifest, dict(json.loads(manifest.read_bytes()), config=cfg))
        nmrflow.complete_candidate(self.out / "A", dict(config=cfg, candidate=cfg["candidates"][0]))
        publish_pbs(self.project, cfg, prediction=True)
        self.assertEqual(list(self.latest()[1]["inputs"]["candidates"]), ["A"])
        mapping = self.project / "assignments.csv"
        mapping.write_text("".join(r for r in mapping.read_text().splitlines(True) if not r.startswith("B,")))
        publish_pbs(self.project, cfg)
        self.assertNotIn('data-export-table="rankings"', self.latest()[2].read_text(encoding="utf8"))

    def test_property_logs_must_be_part_of_the_candidate_inventory(self):
        from report_publication import publish_pbs
        folder = self.out / "A"
        manifest = folder / "conformers.json"
        state = json.loads(manifest.read_bytes())
        row = state["records"][0]["nmr"]
        log = Path(row["NMR_fast"])
        external = self.project / "external"
        shutil.copytree(log.parent, external)
        row["NMR_fast"] = str(external / log.name)
        nmrflow.save(manifest, state)
        nmrflow.complete_candidate(folder, dict(config=self.cfg, candidate=self.cfg["candidates"][0]))
        with self.assertRaisesRegex(ValueError, "outside candidate"):
            publish_pbs(self.project, self.cfg)
        self.assertFalse(self.pointer.exists())

    def test_stereocheck_does_not_borrow_an_untracked_structure(self):
        from report_publication import publish_pbs
        def stereocheck():
            publish_pbs(self.project, self.cfg)
            _, _, page = self.latest()
            return page, (page.parent / "module_exports/stereocheck/stereocheck_results.json").read_bytes()
        page, previous = stereocheck()
        extra = self.project / "normalized/A.sdf"
        extra.parent.mkdir(exist_ok=True)
        extra.write_text("invalid")
        page.unlink()
        self.assertEqual(stereocheck()[1], previous)

    def test_same_inputs_are_serialized_and_every_attachment_is_checked(self):
        from report_publication import publish_pbs
        def caller(_):
            return publish_pbs(self.project, self.cfg)
        with ThreadPoolExecutor(2) as pool:
            left, right = pool.map(caller, range(2))
        self.assertEqual(left["version"], right["version"])
        old, manifest, report = self.latest()
        self.assertEqual(len(list(self.pointer.parent.glob("*/manifest.json"))), 1)
        self.assertTrue(manifest["attachments"])
        for name in manifest["attachments"].values():
            self.assertIn(name, manifest["files"])
            self.assertNotIn("weighted_shielding", name)
        attachment = report.parent / "module_exports/conformers/A/top_conformers.xyz"
        attachment.write_bytes(b"changed")
        caller(0)
        self.assertNotEqual(self.latest()[0]["version"], old["version"])
        self.assertEqual(attachment.read_bytes(), b"changed")

    def test_input_change_and_render_failure_preserve_last_version(self):
        from report_publication import publish_pbs
        import report_evidence
        publish_pbs(self.project, self.cfg)
        old, _, report = self.latest()
        digest = nmrflow.digest(report)
        table = self.project / "experiment.csv"
        before = table.read_text()
        table.write_text(before.replace("C1,C,12", "C1,C,13"))
        render = report_evidence.render_sample

        def interrupted(*a, **kw):
            render(*a, **kw)
            table.write_text(before)

        with patch.object(report_evidence, "render_sample", side_effect=interrupted):
            with self.assertRaisesRegex(ValueError, "changed"):
                publish_pbs(self.project, self.cfg)
        self.assertEqual(self.latest()[0], old)
        with patch.object(report_evidence, "render_sample", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                publish_pbs(self.project, self.cfg, prediction=True)
        self.assertEqual(self.latest()[0], old)
        self.assertEqual(nmrflow.digest(report), digest)
        self.assertEqual(json.loads((self.pointer.parent / "publication_status.json").read_bytes())["state"],
                         "retry_required")

    def test_changed_peaks_plot_and_profile_only_invalidate_the_report(self):
        import report_publication as pub
        original = nmrflow.calculation_config(self.cfg)
        previous = pub.publish_pbs(self.project, self.cfg)["input_sha256"]
        table = self.project / "experiment.csv"
        table.write_text(table.read_text().replace("C1,C,12", "C1,C,13"))
        after = pub.publish_pbs(self.project, self.cfg)["input_sha256"]
        self.assertNotEqual(after, previous)
        previous = after
        mapping = self.project / "assignments.csv"
        mapping.write_bytes(mapping.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n") + b"\r\n")
        after = pub.publish_pbs(self.project, self.cfg)["input_sha256"]
        self.assertNotEqual(after, previous)
        cfg = deepcopy(self.cfg)
        cfg["module_analysis"]["top_n"] = 1
        plot = pub.publish_pbs(self.project, cfg)["input_sha256"]
        self.assertNotEqual(plot, after)
        original_files = pub.render_resources()
        with patch.object(pub, "render_resources", return_value={**original_files, "spectrum_scaling.json": "0"*64}):
            self.assertNotEqual(pub.publish_pbs(self.project, cfg)["input_sha256"], plot)
        self.assertEqual(nmrflow.calculation_config(cfg), original)

    def test_pbs_manual_still_calls_queue_guard(self):
        with self.assertRaisesRegex(AssertionError, "queue"):
            console.compare(self.project)

    def test_batch_failure_never_advances_first_sample(self):
        import experiment_batch
        import report_evidence
        _, cfg, settings = console.sync(self.project, write=False)
        experiment_batch.run_batch(self.project, cfg, settings)
        old = self.latest()[0]
        marker = self.project / "最终结果/最新_single_结果位置.txt"
        original = marker.read_bytes()
        (self.project / "experiment_z.csv").write_bytes((self.project / "experiment.csv").read_bytes())
        render = report_evidence.render_sample

        def fail_second(project, cfg, sample, *args, **kwargs):
            if sample["sample"] == "z":
                raise OSError("interrupted second export")
            render(project, cfg, sample, *args, **kwargs)

        with patch.object(report_evidence, "render_sample", side_effect=fail_second):
            with self.assertRaisesRegex(OSError, "second export"):
                experiment_batch.run_batch(self.project, cfg, settings)
        self.assertEqual(marker.read_bytes(), original)
        self.assertEqual(self.latest()[0], old)
        self.assertFalse(list(self.pointer.parent.glob(".publishing-*")))

    def test_failure_at_pointer_replacement_does_not_commit_an_orphan(self):
        import report_store
        from report_publication import publish_pbs
        publish_pbs(self.project, self.cfg)
        old = self.latest()[0]
        write = report_store.atomic_text

        def fail_pointer(path, text):
            if path == self.pointer:
                raise OSError("pointer not writable")
            write(path, text)

        with patch.object(report_store, "atomic_text", side_effect=fail_pointer):
            with self.assertRaisesRegex(OSError, "pointer"):
                publish_pbs(self.project, self.cfg, prediction=True)
        self.assertEqual(self.latest()[0], old)
        self.assertEqual(report_store.latest(self.project)["version"], old["version"])

    def test_tampered_source_blocks_reuse(self):
        from report_publication import publish_pbs
        publish_pbs(self.project, self.cfg)
        old = self.latest()[0]
        Path(self.log).write_text("altered")
        with self.assertRaises(ValueError):
            publish_pbs(self.project, self.cfg)
        self.assertEqual(self.latest()[0], old)

    def test_later_render_cannot_damage_an_earlier_sample(self):
        import report_evidence
        from report_publication import publish_pbs
        publish_pbs(self.project, self.cfg)
        old = self.latest()[0]
        (self.project / "experiment_z.csv").write_bytes((self.project / "experiment.csv").read_bytes())
        render = report_evidence.render_sample

        def damage(project, cfg, sample, folder, *args, **kwargs):
            render(project, cfg, sample, folder, *args, **kwargs)
            if sample["sample"] == "z":
                (folder.parent / "single/model_shift_results.csv").write_text("broken")

        with patch.object(report_evidence, "render_sample", side_effect=damage):
            with self.assertRaises(ValueError):
                publish_pbs(self.project, self.cfg)
        self.assertEqual(self.latest()[0], old)

    def test_recheck_both_staged_and_reused_files_after_reading_inputs(self):
        import report_publication as pub
        import report_store
        pub.publish_pbs(self.project, self.cfg)
        old, _, page = self.latest()
        for reuse in (False, True):
            dependencies = pub._dependencies
            calls = []

            def remove(*args, **kwargs):
                calls.append(None)
                if len(calls) == 2:
                    if reuse:
                        target = page
                    else:
                        target, = self.pointer.parent.glob(".publishing-*/release_*/single/诊断报告.html")
                    target.unlink()
                return dependencies(*args, **kwargs)

            with patch.object(pub, "_dependencies", side_effect=remove):
                with self.assertRaises(ValueError):
                    pub.publish_pbs(self.project, self.cfg, prediction=not reuse)
            self.assertEqual(json.loads(self.pointer.read_bytes()), old)
        pub.publish_pbs(self.project, self.cfg)
        self.assertNotEqual(report_store.latest(self.project)["version"], old["version"])

    def test_reject_missing_snapshot_or_unusable_html(self):
        import report_evidence
        from report_publication import publish_pbs
        render = report_evidence.render_sample
        for lose_table in (True, False):
            def damage(project, cfg, sample, folder, inputs, *args, **kwargs):
                render(project, cfg, sample, folder, inputs, *args, **kwargs)
                if lose_table:
                    (inputs / "experiment.csv").unlink()
                else:
                    (folder / "诊断报告.html").write_text("<!DOCTYPE html><html><body></body></html>")
            with self.subTest(table=lose_table), patch.object(report_evidence, "render_sample", side_effect=damage):
                with self.assertRaises(ValueError):
                    publish_pbs(self.project, self.cfg)
                self.assertFalse(self.pointer.exists())


class ManagedPublicationTests(FlowCase):
    def test_full_freeze_required_and_seal_rechecked(self):
        from managed_reports import publish_local
        self.execute("A")
        pointer = self.project / "results/latest.json"
        with self.assertRaises(ValueError):
            publish_local(self.ledger, self.run_id, site=self.site)
        self.assertFalse(pointer.exists())
        self.execute("B")
        before = list(self.calls)
        with patch("project_console.queue_guard", side_effect=AssertionError("queue")):
            publish_local(self.ledger, self.run_id, site=self.site)
            self.assertEqual(self.assess()["verified"], ["A", "B"])
            old = pointer.read_bytes()
            (self.output / "B/sampling/receipt.json").unlink()
            with self.assertRaises(ValueError):
                publish_local(self.ledger, self.run_id, site=self.site)
            self.assertEqual(pointer.read_bytes(), old)
        self.assertEqual(self.calls, before)
