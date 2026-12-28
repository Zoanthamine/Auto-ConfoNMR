"""T18. A self-consistent P05 receipt alone cannot authorize ledger charges."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

from ledger_project import verified_project
import local_project
from resource_budget import plan_budget
from site_probes import fingerprint
from test_freeze_local import LocalCase, snapshot
from test_plan_budget import LIMITS, REQUEST


class LedgerProjectTests(LocalCase):
    def verify(self, receipt):
        return verified_project(self.project, site=self.site, freeze_id=receipt["freeze_id"])

    def rewrite(self, plan, receipt):
        """Recompute every public digest, as a project editor could."""
        plan.pop("plan_id")
        plan["plan_id"] = fingerprint(plan)
        raw = json.dumps(plan, ensure_ascii=False).encode("utf-8")
        (self.project / "plan.json").write_bytes(raw)
        receipt["plan_id"] = plan["plan_id"]
        if receipt["files"] is not None:
            receipt["files"]["plan.json"] = hashlib.sha256(raw).hexdigest()
        receipt.pop("freeze_id")
        receipt["freeze_id"] = fingerprint(receipt)
        (self.project / "local-freeze.json").write_text(json.dumps(receipt), encoding="utf-8")

    def test_null_inventory_must_not_skip_file_checks(self):
        plan, receipt = self.create()
        receipt["files"] = None
        self.rewrite(plan, receipt)
        (self.project / "计算方案.md").write_bytes(b"changed after freeze")
        with self.assertRaises(ValueError):
            local_project.check(self.project, site=self.site)

    def test_redigested_budget_cannot_undercharge_the_job(self):
        plan, receipt = self.create()
        plan["budget"]["memory_bytes"] = 1
        self.rewrite(plan, receipt)
        with self.assertRaises(ValueError):
            self.verify(receipt)

    def test_read_only_projection_with_explicit_freeze_id(self):
        plan, receipt = self.create()
        before = snapshot(self.project)
        with patch.object(local_project, "check", wraps=local_project.check) as check:
            self.assertEqual(self.verify(receipt), dict(
                project=os.path.normcase(str(self.project)), freeze_id=receipt["freeze_id"],
                candidates=["A", "B"], budget=plan["budget"], scratch=str(self.project)))
            check.assert_called_once()
        self.assertEqual(snapshot(self.project), before)
        for wrong in ("0" * 64, "", None, False):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                verified_project(self.project, site=self.site, freeze_id=wrong)

    def test_explicit_scratch_and_concurrency(self):
        scratch = self.root / "scratch"
        scratch.mkdir()
        self.site["scratch_root"] = str(scratch / ".." / "scratch")
        plan, receipt = self.create(request=dict(REQUEST, concurrent=2))
        state = self.verify(receipt)
        self.assertEqual(state["scratch"], str(scratch))
        self.assertEqual(state["budget"], plan["budget"])
        scratch.rmdir()
        with self.assertRaises(ValueError):
            self.verify(receipt)

    def test_normalized_worker_path_and_reordered_pdb_only_candidates(self):
        self.project = self.root / "Trial Case"
        manifest = json.loads(self.files["studio_export.json"])
        manifest["candidates"].reverse()
        for item in manifest["candidates"]:
            del self.files[item.pop("sdf")]
        self.files["studio_export.json"] = json.dumps(manifest)
        plan, receipt = self.create()
        self.assertEqual(plan["config"]["candidates"][0]["input"], "inputs/B.pdb")
        record = self.verify(receipt)
        self.assertEqual(record["candidates"], ["A", "B"])
        self.assertEqual(verified_project(record["project"], site=self.site, freeze_id=receipt["freeze_id"]),
                         record)

    def test_redigested_budget_must_match_every_v5_field_and_type(self):
        original, receipt = self.create()
        for change in (dict(concurrent=True), dict(total_cores=4.0), dict(extra=0),
                       dict(max_concurrent=3), dict(limits={}),
                       plan_budget(LIMITS, dict(REQUEST, cores=3))):
            plan = deepcopy(original)
            plan["budget"].update(change)
            self.rewrite(plan, receipt)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verify(receipt)

    def test_concurrency_cannot_exceed_candidate_count(self):
        plan, receipt = self.create()
        limits = dict(LIMITS, affinity_cores=12, available_bytes=48 * 2**30)
        plan["budget"] = plan_budget(limits, dict(REQUEST, concurrent=3))
        self.rewrite(plan, receipt)
        with self.assertRaises(ValueError):
            self.verify(receipt)

    def test_versions_must_be_integers_even_when_they_compare_equal(self):
        plan, receipt = self.create()
        for record, field in ((plan, "version"), (receipt, "schema_version")):
            with self.subTest(field=field):
                record[field] = True
                self.rewrite(plan, receipt)
                with self.assertRaises(ValueError):
                    self.verify(receipt)
                record[field] = 1

    def test_candidate_identity_and_input_must_match_the_frozen_source(self):
        original, receipt = self.create()
        for change in (dict(id="B"), dict(input="inputs/B.sdf"), dict(structure_sha256="0" * 64)):
            plan = deepcopy(original)
            plan["source"]["candidates"][0].update(change)
            self.rewrite(plan, receipt)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verify(receipt)

    def test_check_does_not_cover_later_file_replacement(self):
        _, receipt = self.create()
        check = local_project.check
        for name in ("plan.json", "job.json", "inputs/A.sdf"):
            path = self.project / name
            raw = path.read_bytes()

            def change_after_check(*args, **kwargs):
                record = check(*args, **kwargs)
                path.write_bytes(raw + b" ")
                return record

            with (self.subTest(name=name), patch.object(local_project, "check", change_after_check),
                  self.assertRaises(ValueError)):
                self.verify(receipt)
            path.write_bytes(raw)

    def test_refuse_nonlocal_unverified_or_changed_project(self):
        _, receipt = self.create()
        for site in (dict(self.site, kind="pbs"), dict(self.site, id="other")):
            with self.assertRaises(ValueError):
                verified_project(self.project, site=site, freeze_id=receipt["freeze_id"])
        with patch.object(local_project, "check", return_value=None), self.assertRaises(ValueError):
            self.verify(receipt)
        Path(self.site["software"]["crest"]).unlink()
        with self.assertRaises(ValueError):
            self.verify(receipt)
