"""PBS report checkpoint regressions. Synthetic data and a private cache only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pbs_delivery import OfflineReport, retrieve
import pbs_release as release
from report_origin import require_origin
from report_store import latest
from simlab.delivery_flow import DeliveryLab, snapshot
from simlab import node_reports, node_runner, queue


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="confonmr-sim-report-"))).resolve()
        self.lab = DeliveryLab(self.root)
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("offline tests")))

    def register(self, **overrides):
        lab = self.lab
        args = dict(project=lab.remote, origin=lab.origin, snapshot=snapshot(lab.origin),
                    parameters_sha256=lab.parameters, expected_inputs_sha256=lab.expected_inputs,
                    callback=lab.callback)
        return release.register(**{**args, **overrides})

    def test_s04_witness_publication_and_download_no_new_job_or_worker(self):
        with node_runner.run("ok") as (execution, work, scheduler):
            sandbox = self.root / "s04"
            sandbox.mkdir()
            observed = node_reports.publish(sandbox, execution, execution["results"], "ok")
            self.assertTrue(observed["verified"])
            before = scheduler.events(), node_runner.workers(work)
            self.lab.publish(snapshot(self.lab.origin, execution["results"]))
            self.lab.retrieve()
            self.lab.preview()
            self.assertEqual((scheduler.events(), node_runner.workers(work)), before)

    def test_pending_conflicting_or_incomplete_terminal_proof(self):
        lab = self.lab
        for fields in (dict(queue_state="running"), dict(state="unknown"), dict(exit_status=False),
                       dict(job_id="1"), dict(exit_status=1), dict(results={"A": "success"}),
                       dict(candidates=["A", "A"]), dict(artifacts={"A": "wrong", "B": "0"*64}),
                       dict(results={"A": "success", "B": "retryable"})):
            observed = snapshot(lab.origin)
            observed["batches"][0].update(fields)
            with self.assertRaises(ValueError):
                lab.publish(observed)
        for field in ("site", "project", "account", "config_sha256", "offline"):
            with self.assertRaises(ValueError):
                lab.publish(dict(snapshot(lab.origin), **{field: "different"}))
        observed = snapshot(lab.origin)
        observed["batches"] *= 2
        with self.assertRaises(ValueError):
            lab.publish(observed)
        self.assertFalse((lab.remote / "results/latest.json").exists())
        self.assertIsNone(lab.release)

    def test_cancelled_batch_requires_explicit_repair_of_remaining_candidate(self):
        lab = self.lab
        observed = snapshot(lab.origin)
        batch, = observed["batches"]
        batch.update(queue_state="cancelled", exit_status=271)
        batch["results"]["B"] = "retryable"
        del batch["artifacts"]["B"]
        with self.assertRaises(ValueError):
            lab.publish(observed)
        retry = dict(batch, request="b"*64, job_id="2.pbs.test", candidates=["B"],
                     queue_state="finished", exit_status=0, results={"B": "success"},
                     artifacts={"B": "f"*64})
        observed["batches"].append(retry)
        self.assertEqual(lab.publish(observed)["report"], "ready")

    def test_missing_callback_bad_subject_parameters_and_old_pointer(self):
        lab = self.lab
        lab.publish()
        self.assertEqual(self.register(), lab.release)
        self.assertEqual(latest(lab.remote)["inputs"]["authority"], "pbs")
        with self.assertRaises(ValueError):
            require_origin(latest(lab.remote)["inputs"], "managed", freeze_id="0"*64)
        for changes in (dict(account="other"), dict(site="other"), dict(project="other"),
                        dict(workflow_sha256="0"*64), dict(input_sha256="0"*64), dict(samples=("X",))):
            with self.assertRaises(ValueError):
                self.register(origin=replace(lab.origin, **changes))
        for change in (dict(callback=None), dict(callback=dict(lab.callback, status="failed")),
                       dict(parameters_sha256="1"*64)):
            with self.assertRaises(ValueError):
                self.register(**change)
        old = lab.export()
        callback = lab.callback
        lab.publish(revision=2)
        with self.assertRaises(ValueError):
            self.register(callback=callback)
        with self.assertRaises((PermissionError, ValueError)):
            old.check()

    def test_concurrent_callbacks_converge_and_remote_damage_is_not_registered(self):
        lab = self.lab
        with ThreadPoolExecutor(max_workers=2) as workers:
            versions = list(workers.map(lambda _: lab.publish()["remote_version"], range(2)))
        self.assertEqual(versions[0], versions[1])
        self.assertEqual(len(list((lab.remote / "results").glob("release_*"))), 1)
        lab.retrieve()
        page = lab.remote / "results" / versions[0] / "S/诊断报告.html"
        page.write_bytes(b"replaced")
        with self.assertRaises(ValueError):
            self.register()
        self.assertEqual(lab.preview()["version"], versions[0])

    def test_publish_rejects_changed_candidate_and_workflow_after_review(self):
        import report_store
        original = report_store.publish

        def drift(project, source, render):
            data = source()
            data["workflow"] = "0"*64
            data["candidates"]["A"]["input_sha256"] = "1"*64
            return original(project, source, render)

        with patch.object(report_store, "publish", drift), self.assertRaises(ValueError):
            self.lab.publish()
        self.assertIsNone(self.lab.release)

    def test_onsite_repair_and_separately_confirmed_queued_comparison(self):
        lab = self.lab
        lab.publish()
        status = snapshot(lab.origin)
        scheduler = self.enterContext(queue.open_queue())

        class Station:
            location = "in-place"
            intents = lab.remote

            def preview(self, action):
                return release.recovery(lab.origin, status, action, self.location)

            def publish_in_place(self, plan):
                return lab.publish(status, revision=2)

            def enqueue_postprocess(self, plan):
                return scheduler.qsub(["postprocess"], name=plan.action)

        host = Station()
        original = lab.release
        plan = host.preview("republish")
        self.assertEqual(plan.qsub, 0)
        release.recover(plan, plan, host)
        with self.assertRaises(FileExistsError):
            release.recover(plan, plan, Station())
        self.assertNotEqual(original, lab.release)
        self.assertEqual(scheduler.accepted(), [])
        host.location = "queue"
        with self.assertRaises(PermissionError):
            release.recover(plan, plan, host)
        plan = host.preview("compare")
        self.assertEqual(plan.qsub, 1)
        with self.assertRaises(PermissionError):
            release.recover(plan, None, host)
        self.assertEqual(scheduler.accepted(), [])
        release.recover(plan, plan, host)
        with self.assertRaises(FileExistsError):
            release.recover(plan, plan, host)
        job, = scheduler.accepted()
        self.assertEqual((job["name"], job["candidates"]), ("compare", ["postprocess"]))
        lost = host.preview("republish")
        with patch.object(host, "enqueue_postprocess", side_effect=ConnectionError), self.assertRaises(ConnectionError):
            release.recover(lost, lost, host)
        with self.assertRaises(FileExistsError):
            release.recover(lost, lost, host)
        self.assertEqual(scheduler.accepted(), [job])

    def test_no_export_and_private_scope_separation(self):
        lab = self.lab
        lab.publish()
        manifest = latest(lab.remote)
        lab.scope = "none"
        self.assertEqual(lab.retrieve()["delivery"], "on-site")
        self.assertEqual(lab.bytes, 0)
        self.assertFalse(list(lab.local.iterdir()))
        with self.assertRaises(PermissionError):
            lab.export()
        lab.scope = "derived"
        self.assertEqual(lab.retrieve()["excluded"], 4)
        self.assertEqual({r["name"] for r in lab.events if r["action"] == "download"},
                         {"S/诊断报告.html", "S/model_shift_results.csv"})
        self.assertEqual(len(lab.preview()["files"]), 1)
        private = self.root / "private"
        private.mkdir()
        full = DeliveryLab(private, scope="full")
        full.publish()
        self.assertEqual(full.retrieve()["excluded"], 0)
        self.assertEqual(len(full.preview()["files"]), 2)
        source = full.export()
        full.scope = full.approved = source.scope = "derived"
        with self.assertRaises(PermissionError):
            source.read("S/model_experiment.csv", 0)
        lab.scope = "full"
        with self.assertRaises(PermissionError):
            lab.export()
        self.assertEqual(latest(lab.remote), manifest)

    def test_resume_skips_verified_blocks_repairs_same_size_damage(self):
        lab = DeliveryLab(self.root, large=True)
        lab.publish()
        with self.assertRaises(ConnectionError):
            lab.retrieve(interrupt_after=2)
        self.assertIsNone(lab.ticket)
        part, = lab.local.glob("pending-*/file-0")
        self.assertEqual(part.stat().st_size, release.BLOCK * 2)
        with part.open("r+b") as stream:
            stream.write(b"x")
        stats = lab.retrieve()
        self.assertEqual(stats["reused"], release.BLOCK)
        self.assertEqual([e["block"] for e in lab.events if e.get("name", "").endswith("csv")],
                         [0, 1, 0, 2])
        self.assertEqual(lab.retrieve()["received"], 0)

    def test_network_revoke_disk_and_block_failure_preserve_previous(self):
        lab = self.lab
        lab.publish()
        lab.retrieve()
        first = lab.ticket
        lab.publish(revision=2)
        with patch("pbs_delivery.shutil.disk_usage") as disk, self.assertRaises(OSError):
            disk.return_value.free = 0
            lab.retrieve()
        with self.assertRaises(ValueError):
            lab.retrieve(transport=lambda *args: b"wrong")
        transport = lab.export()

        def revoke(name, number):
            data = transport.read(name, number)
            lab.scope = "none"
            return data

        with self.assertRaises(PermissionError):
            lab.retrieve(transport=revoke)
        lab.scope = "derived"
        lab.authorize = lambda: False
        with self.assertRaises(PermissionError):
            lab.retrieve()
        self.assertEqual(lab.preview()["version"], first.version)

    def test_source_and_desktop_must_still_be_current_before_switch(self):
        lab = self.lab
        lab.publish()
        lab.retrieve()
        first = lab.ticket
        lab.publish(revision=2)
        export = lab.export()

        def swap(name, number):
            data = export.read(name, number)
            lab.publish(revision=3)
            return data

        with self.assertRaises((ValueError, PermissionError)):
            lab.retrieve(transport=swap)
        self.assertEqual(lab.preview()["version"], first.version)
        source = lab.export()
        check = source.check
        path = lab.local / "current.json"
        original = path.read_bytes()

        def local_swap(*, final=False):
            check(final=final)
            if final:
                path.write_bytes(b"{}")

        source.check = local_swap
        with self.assertRaises(ValueError):
            retrieve(lab.local, source, lab.release, lab.scope, previous=first)
        self.assertEqual(json.loads(path.read_bytes()), {})
        path.write_bytes(original)
        self.assertEqual(lab.preview()["version"], first.version)
        self.assertEqual(lab.retrieve()["received"], 0)  # interrupted after directory rename

    def test_offline_reopen_opaque_attachment_keys_and_cross_report_rejection(self):
        lab = self.lab
        lab.publish()
        lab.retrieve()
        old = lab.ticket
        old_key, = lab.preview()["files"]
        reopened = DeliveryLab(self.root)
        reopened.online = False
        view = reopened.preview()
        key, = view["files"]
        self.assertIn(key, view["html"])
        self.assertEqual(sha256(reopened.download(key).content).hexdigest(), view["files"][key]["sha256"])
        for invalid in ("../../job.json", "model_shift_results.csv", old_key):
            with self.assertRaises(KeyError):
                reopened.download(invalid)
        with self.assertRaises(PermissionError):
            DeliveryLab(self.root, account="elsewhere")
        with self.assertRaises(ValueError):
            OfflineReport(lab.local, old, lab.origin, "X")
        lab.publish(revision=2)
        lab.retrieve()
        with self.assertRaises(ValueError):
            OfflineReport(lab.local, old, lab.origin, lab.sample)
        self.assertEqual(reopened.download(key).name, "model_shift_results.csv")
        current, = lab.preview()["files"]
        (lab.local / lab.ticket.index_sha256 / "file-0").write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            lab.download(current)
        with self.assertRaises(ValueError):
            lab.preview()

    def test_unsafe_or_aliased_paths_and_linked_partial(self):
        for names in (["../a"], ["A:foo"], ["a", "A"], ["S/a", "s/b"], ["a", "a/b"],
                      ["a", "a"], ["CON.csv"], ["S\\bad"], ["/tmp/a"]):
            with self.assertRaises(ValueError):
                release.safe_paths(names)
        lab = self.lab
        lab.publish()
        with self.assertRaises(ConnectionError):
            lab.retrieve(interrupt_after=1)
        path, = lab.local.glob("pending-*/file-0")
        os.link(path, self.root / "unexpected")
        with self.assertRaises(ValueError):
            lab.retrieve()
        self.assertIsNone(lab.ticket)
