"""B33–B35: the replacement port cannot reach a real site, shell or scientific runtime."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import nmrflow
import pbs_receipts
import pbs_scheduler
import project_console
from simlab.job_port import JobPort, open_jobs, window
from test_pbs_submission import site_config
from workflow_lock import GateBusy


def stamps(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in root.rglob("*")}


class Jobs(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("External process")))
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        site = self.project / "workflow/config/cluster.json"
        site.parent.mkdir(parents=True)
        site.write_text(json.dumps(site_config(self.project)), "utf8")
        self.cfg = dict(candidates=[dict(id=cid) for cid in "ABCDE"], cores=4, memory_gb=12)
        self.job = self.project / "job.json"
        self.job.write_text(json.dumps(self.cfg), "utf8")
        self.jobs, self.q = self.enterContext(open_jobs(self.project))
        self.port = self.jobs.port
        self.plan = self.jobs.preview()
        self.request = self.plan["request"]

    def calls(self, name):
        return [event for event in self.q.events() if event["command"] == name]

    def test_preview_excludes_verified_and_is_exactly_confirmed(self):
        self.assertEqual(self.plan["groups"], [["A", "B"], ["C", "D"], ["E"]])
        self.assertEqual(self.plan["qsub"], 3)
        self.assertEqual(self.plan["resources"]["memory_gb"], 12)
        for key, value in (("qsub", 1), ("groups", [["A"]]), ("request", "0" * 64), ("retry", 0)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.jobs.submit(dict(self.plan, **{key: value}))
        self.port.reused.add((self.jobs.config, "A"))
        self.assertEqual(self.jobs.preview()["skipped"], {"A": "verified"})
        with self.assertRaises(ValueError):
            self.jobs.submit(self.plan)
        self.assertFalse(self.calls("qsub"))

    def test_gate_and_persistent_intent_shared_with_original_entry(self):
        with project_console._submission_gate(self.project), self.assertRaises(GateBusy):
            self.jobs.submit(self.plan)
        entered, resume = threading.Event(), threading.Event()
        original = self.port.submit

        def pause(ticket, resources):
            if ticket.number == 1:
                entered.set()
                if not resume.wait(10):
                    raise AssertionError("Missing resume")
            return original(ticket, resources)

        with patch.object(self.port, "submit", pause), ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.jobs.submit, self.plan)
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(self.calls("qsub"), [])
                self.assertIn("待核实", pbs_scheduler.observe(self.project, offline=True))
                with self.assertRaises(GateBusy):
                    project_console.submit(self.project, 2)
                with self.assertRaises(GateBusy):
                    window(self.project, self.port).submit(self.plan)
            finally:
                resume.set()
            first.result(10)
        with self.assertRaises(ValueError):
            window(self.project, JobPort(self.q)).submit(self.plan)
        with self.assertRaisesRegex(ValueError, "已受理"):
            pbs_scheduler.plan(self.project, self.cfg, list("ABCDE"), 2,
                               nmrflow.calculation_config(self.cfg))
        self.assertEqual(len(self.calls("qsub")), 3)

    def test_response_loss_reopen_reconcile_and_confirm_only_e(self):
        self.q.inject(2, "lost")
        result = self.jobs.submit(self.plan)
        self.assertEqual([r["state"] for r in result["batches"]], ["accepted", "unknown", "unsent"])
        self.assertEqual([r["job_id"] for r in result["batches"]], ["1.pbs.test", None, None])
        reopened = window(self.project, JobPort(self.q))
        with self.assertRaises(ValueError):
            reopened.submit(self.plan)
        with self.assertRaises(ValueError):
            reopened.preview()
        before = stamps(self.project)
        self.assertEqual(reopened.status()["counts"]["unknown"], 1)
        self.assertEqual(before, stamps(self.project))
        self.assertEqual(reopened.reconcile()["counts"]["accepted"], 2)
        self.assertEqual(len(self.calls("qsub")), 2)
        new = reopened.preview()
        self.assertEqual(new["groups"], [["E"]])
        self.assertNotEqual(new["request"], self.request)
        result = reopened.submit(new)
        self.assertEqual(result["counts"], dict(accepted=3, unknown=0, unsent=0, rejected=0))
        self.assertEqual(result["history"][0]["state"], "unsent")
        self.assertEqual([row["candidates"] for row in self.q.accepted()], self.plan["groups"])

    def test_explicit_rejection_consumes_no_admission(self):
        self.q.inject(2, "reject")
        result = self.jobs.submit(self.plan)
        self.assertEqual(result["counts"], dict(accepted=1, unknown=0, unsent=1, rejected=1))
        self.assertEqual(self.jobs.preview()["groups"], [["C", "D"], ["E"]])
        self.assertEqual(len(self.q.accepted()), 1)

    def test_wrong_full_receipt_then_unavailable_witness_does_not_authorize(self):
        self.q.inject(1, "bad-receipt")
        self.assertEqual(self.jobs.submit(self.plan)["counts"]["unknown"], 1)
        with patch.object(self.port, "receipt", return_value=None):
            self.assertEqual(self.jobs.reconcile()["counts"]["unknown"], 1)
        self.assertEqual(len(self.calls("qsub")), 1)
        self.assertEqual(self.jobs.reconcile()["batches"][0]["job_id"], "1.pbs.test")

    def test_wrong_time_and_partial_or_changed_site_receipt(self):
        self.q.inject(1, "lost")
        self.jobs.submit(self.plan)
        receipt = self.port.receipt
        for changes in (dict(job_id="1"), dict(accepted_at=1), dict(accepted_at=-1), dict(ticket="x")):
            with self.subTest(changes=changes), patch.object(
                    self.port, "receipt", side_effect=lambda t: dict(receipt(t), **changes)):
                with self.assertRaises(ValueError):
                    self.jobs.reconcile()
        self.assertEqual(self.jobs.status()["counts"]["unknown"], 1)
        self.assertEqual(len(self.calls("qsub")), 1)

    def test_modified_project_or_different_account_and_legacy_job_block(self):
        self.jobs.submit(self.plan)
        with self.assertRaises(ValueError):
            window(self.project, JobPort(self.q, user="other-user"))
        self.port.user = "other-user"
        with self.assertRaises(PermissionError):
            self.jobs.status()
        self.port.user = "pbs-user"
        (self.project / pbs_receipts.LEGACY).write_text('{"job_id":"66.pbs.test"}', "utf8")
        with self.assertRaises(ValueError):
            self.jobs.status()
        self.job.write_text("{}", "utf8")
        with self.assertRaises(ValueError):
            self.jobs.submit(self.plan)
        self.assertNotIn("66.pbs.test", [e["target"] for e in self.calls("qstat")])

    def test_verify_body_and_session_renewal_required_for_writes(self):
        frozen = dict(site=self.port.site, owner=self.port.user, project=self.project.name,
                      config_sha256=self.jobs.config, workflow_sha256="a" * 64)
        client = window(self.project, self.port, verify=lambda: frozen)
        plan = client.preview()
        frozen["workflow_sha256"] = "b" * 64
        with self.assertRaises(ValueError):
            client.submit(plan)
        self.port.grants.remove("submit")
        with self.assertRaises(PermissionError):
            self.jobs.submit(self.plan)
        self.assertFalse(self.calls("qsub"))

    def test_poll_coalescing_backoff_disconnect_and_expired_history(self):
        self.jobs.submit(self.plan)
        self.q.advance(1)
        self.q.inject(4, "mixed")
        before = stamps(self.project)
        second = window(self.project, self.port)
        result = self.jobs.status()
        self.assertEqual(result["batches"][0]["queue_state"], "unknown")
        self.assertEqual(result["batches"][1]["queue_state"], "running")
        self.assertEqual(result, second.status())
        self.assertEqual(len(self.calls("qstat")), 6)
        self.port.online = False
        offline = self.jobs.status()
        self.assertTrue(offline["offline"])
        self.assertEqual(offline["batches"][1]["last_confirmed"], 1)
        self.assertEqual(len(self.calls("qstat")), 6)
        self.port.online = True
        self.q.advance(1)
        second.status()
        self.assertEqual(len(self.calls("qstat")), 8)
        self.q.advance(8)
        expired = self.jobs.status()
        self.assertEqual({r["queue_state"] for r in expired["batches"]}, {"unknown"})
        self.assertFalse(self.jobs.retry_preview()["qsub"])
        self.assertEqual(before, stamps(self.project))
        self.assertEqual((len(self.calls("qsub")), len(self.calls("qdel"))), (3, 0))

    def test_queue_exit_candidate_report_and_delivery_are_independent(self):
        self.jobs.submit(self.plan)
        self.q.advance(3)
        first = self.jobs.status()
        self.assertEqual(first["batches"][0]["exit_status"], 0)
        self.assertEqual(first["batches"][0]["results"]["A"], "unknown")
        self.port.finish()
        self.q.advance(5)
        after = self.jobs.status()
        self.assertEqual(after["batches"][0]["results"]["A"], "success")
        self.assertEqual(after["batches"][0]["log_summary"], "exit_status=0")
        self.assertEqual((after["report"], after["delivery"]), ("unknown", "unknown"))
        self.port.published = "ready"
        self.assertEqual(self.jobs.status()["report"], "ready")
        self.assertFalse(self.jobs.retry_preview()["qsub"])

    def test_cancel_requires_whole_live_job_and_current_rights(self):
        self.jobs.submit(self.plan)
        impact = self.jobs.cancel_preview(self.request, 2)
        self.assertEqual(impact["candidates"], ["C", "D"])
        for changed in (None, dict(impact, job_id="2"), dict(impact, candidates=["C"]),
                        dict(impact, account="other-user"), dict(impact, number=1)):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.jobs.cancel(changed)
        self.port.grants.remove("cancel")
        with self.assertRaises(PermissionError):
            self.jobs.cancel(impact)
        self.port.grants.add("cancel")
        self.port.user = "other-user"
        with self.assertRaises(PermissionError):
            self.jobs.cancel(impact)
        self.port.user = "pbs-user"
        with self.q._transaction() as db:
            db.execute("UPDATE admissions SET tick=1 WHERE job_id='2.pbs.test'")
        with self.assertRaises(ValueError):
            self.jobs.cancel(impact)
        self.assertFalse(self.calls("qdel"))

    def test_conflicting_fields_on_recheck_cannot_authorize_qdel(self):
        self.jobs.submit(self.plan)
        impact = self.jobs.cancel_preview(self.request, 2)
        query = self.port.query
        for extra in ("Job_Owner = other@lab.invalid extra", "Job_Owner = ", "Queue = sim-cpu",
                      "Job_Owner\t= other@lab.invalid", "Queue\t= sim-cpu",
                      "queue = pub_cpu", "exit_status = 0", "Exit_Status = 271"):
            def duplicate(*args):
                reply = query(*args)
                reply.stdout += "    " + extra + "\n"
                return reply

            with self.subTest(extra=extra), patch.object(self.port, "query", duplicate):
                with self.assertRaises(ValueError):
                    self.jobs.cancel(impact)
        self.assertFalse(self.calls("qdel"))

    def test_lost_cancel_reply_cannot_be_retried_and_protects_completed_candidates(self):
        self.jobs.submit(self.plan)
        self.q.advance(1)
        impact = self.jobs.cancel_preview(self.request, 2)
        original = self.port.cancel

        def lost(*args):
            original(*args)
            raise ConnectionError("Lost cancel response")

        with patch.object(self.port, "cancel", lost):
            self.assertEqual(self.jobs.cancel(impact)["batches"][1]["cancel"], "pending")
        with self.assertRaises(ValueError):
            window(self.project, JobPort(self.q)).cancel(impact)
        self.assertEqual([e["affected"] for e in self.calls("qdel")], [["C", "D"]])
        self.assertEqual(self.jobs.retry_preview()["groups"], [])
        self.q.advance(1)
        self.port.finish(completed=["C"], failed=["D"])
        self.assertEqual(self.jobs.status()["batches"][1]["cancel"], "confirmed")
        self.assertEqual(self.jobs.preview()["groups"], [])
        retry = self.jobs.retry_preview()
        self.assertEqual(retry["groups"], [["D"]])
        self.assertEqual(retry["skipped"]["C"], "success")
        self.assertEqual(len(self.calls("qsub")), 3)
        self.jobs.submit(retry)
        self.assertEqual(self.q.accepted()[-1]["candidates"], ["D"])
        with self.assertRaises(ValueError):
            self.jobs.submit(retry)
        self.assertEqual(len(self.calls("qsub")), 4)

    def test_natural_completion_wins_cancel_race(self):
        self.jobs.submit(self.plan)
        impact = self.jobs.cancel_preview(self.request, 2)
        original = self.port.cancel

        def end(*args):
            self.q.advance(3)
            original(*args)

        with patch.object(self.port, "cancel", end):
            row = self.jobs.cancel(impact)["batches"][1]
        self.assertEqual((row["cancel"], row["exit_status"]), ("finished", 0))
        self.assertEqual(self.calls("qdel")[0]["affected"], [])
        self.assertFalse(self.jobs.retry_preview()["qsub"])


if __name__ == "__main__":
    unittest.main()
