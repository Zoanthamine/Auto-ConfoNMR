"""A09/B21. Independent origins, mixed scientific evidence and release identity."""
import ast
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from managed_contract import ChannelError
import project_console
from report_delivery import Ports, Versions
import report_origin
import report_publication as publisher
import report_store
from studio_delivery import Delivery
from studio_engine import Engine
from studio_reports import RegisteredReport
from test_gaussian_disabled import make_project


def evidence(name, data):
    if dest := os.getenv("REPORT_TEST_EVIDENCE"):
        (Path(dest) / (name + ".json")).write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


class Origins(unittest.TestCase):
    def test_orthogonal_routes_and_candidate_proofs(self):
        rows = {}
        for kind in ("managed", "pbs", "replay"):
            row = (dict(attempt="a"*32, seal="b"*64, manifest="c"*64) if kind == "managed" else
                   dict(manifest="a"*64, input_sha256="c"*64, artifacts="d"*64))
            inputs = dict(authority=kind, freeze_id="f"*64 if kind == "managed" else None,
                          config=dict(candidates=[dict(id="A")]), candidates={"A": row})
            rows[kind] = {}
            for expected in ("managed", "pbs", "replay"):
                freeze = "f"*64 if expected == "managed" else None
                if kind == expected:
                    report_origin.require_origin(inputs, expected, freeze_id=freeze)
                    rows[kind][expected] = "verified"
                else:
                    with self.assertRaises(ValueError):
                        report_origin.require_origin(inputs, expected, freeze_id=freeze)
                    rows[kind][expected] = "rejected"
            for change in (dict(authority=None), dict(freeze_id="1"*64), dict(candidates={}),
                           dict(candidates={"A": dict(row, unexpected="a"*64)}),
                           dict(config=dict(candidates=[dict(id="A"), dict(id="B")]))):
                with self.assertRaises(ValueError):
                    report_origin.require_origin(dict(inputs, **change), kind, freeze_id=inputs["freeze_id"])
            if kind == "managed":
                repeated = dict(inputs, candidates={"A": row, "B": dict(row, seal="e"*64)},
                                config=dict(candidates=[dict(id="A"), dict(id="B")]))
                with self.assertRaisesRegex(ValueError, "attempt"):
                    report_origin.require_origin(repeated, kind, freeze_id=inputs["freeze_id"])
        evidence("origins", rows)

    def test_host_can_swap_transfer_without_binding_jobs_or_loading_receiver(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / "studio_delivery.py").read_bytes())
        imports = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        imports.update(a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names)
        self.assertFalse(any(n.startswith("wsl_") or n in {"report_store", "studio_reports"} for n in imports))
        send, remote, guard = Mock(side_effect=AssertionError("job port")), Mock(), Mock()
        cfg = dict(candidates=[dict(id="A")])
        inputs = dict(authority="managed", freeze_id="f"*64, config=cfg,
                      candidates={"A": dict(attempt="a"*32, seal="b"*64, manifest="c"*64)})
        original = dict(version="release_" + "a"*32, inputs=inputs, input_sha256=report_origin.fingerprint(inputs))
        remote.manifest.return_value = original
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        bind = Mock(return_value=Ports(Versions(root, guard), remote))
        engine = Engine(None, "one", inputs["freeze_id"], output_bytes=1, scratch_bytes=1, port=send, reports=bind)
        record = dict(project_id="one", freeze_id=inputs["freeze_id"], plan=dict(source=cfg))
        delivery = Delivery(engine, record)
        status = delivery.status(True)
        self.assertEqual(status["state"], "transfer_required")
        delivery.transfer(status["source"], guard, digest=status["source_digest"])
        remote.transfer.assert_called_once_with(status["source"], expected=original, guard=guard)
        remote.manifest.return_value = dict(original, attachments={"new": "other"})
        with self.assertRaises(ChannelError):
            delivery.transfer(status["source"], guard, digest=status["source_digest"])
        remote.transfer.assert_called_once()
        bind.return_value = Ports(Versions(root, guard))
        self.assertEqual(Delivery(engine, record).status(True)["state"], "pending")
        send.assert_not_called()


class Publication(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project, self.cfg, self.output, *_ = make_project(root, full=True)
        self.pointer = self.project / "results/latest.json"
        _, _, self.settings = project_console.sync(self.project, write=False)
        self.calls = {name: self.enterContext(patch(name, side_effect=AssertionError(name))) for name in
                      ("managed_host.launch", "pbs_scheduler.dispatch", "pbs_scheduler.send_one",
                       "nmrflow.run_candidate", "workflow_execution._Candidate.run_orca")}

    def tearDown(self):
        for call in self.calls.values():
            call.assert_not_called()

    def publish(self, *, auto=False, prediction=False):
        result = publisher.publish_pbs(self.project, dict(self.cfg, auto_assign_unassigned=auto),
                                       prediction=prediction, settings=self.settings)
        manifest = report_store.latest(self.project)
        self.assertEqual(manifest["version"], result["version"])
        return manifest

    def test_mixed_same_signal_names_half_pairs_and_opt_in_only(self):
        # Both NMR samples use C1. Only red has a matching assignment table.
        for name in ("experiment", "assignments"):
            (self.project / (name + ".csv")).rename(self.project / (name + "_red.csv"))
        red = self.project / "experiment_red.csv"
        blue = self.project / "experiment_blue.csv"
        blue.write_bytes(red.read_bytes().replace(b"C1,C,12", b"C1,C,23"))
        for name in ("experiment_j", "assignments_j", "experiment_noe", "assignments_noe", "experiment_ecd"):
            (self.project / (name + "_" + name.split("_")[1] + "only.csv")).write_bytes(
                (self.project / (name + ".csv")).read_bytes())
        (self.project / "experiment_j_blue.csv").write_bytes((self.project / "experiment_j.csv").read_bytes())
        (self.project / "assignments_noe_red.csv").write_bytes((self.project / "assignments_noe.csv").read_bytes())
        observed = {}
        for sharing in (False, True):
            self.settings["模块后处理"].update({f"shared_{kind}_experiment": str(sharing)
                                             for kind in ("j", "noe", "ecd")})
            manifest = self.publish()
            rows = {s["sample"]: s for s in manifest["samples"]}
            self.assertEqual(set(rows), {"red", "blue", "jonly", "noeonly", "ecdonly"})
            checks = {}
            for sample in manifest["inputs"]["samples"]:
                name = sample["sample"]
                row = rows[name]
                folder = self.project / row["result"]
                status = {"red": "paired_experiment", "blue": "assignment_required"}.get(name, "theory_only")
                self.assertEqual(row["shift_status"], status)
                self.assertEqual((folder / "comparison_results.json").exists(), name == "red")
                self.assertEqual('data-export-table="rankings"' in (folder / "诊断报告.html").read_text("utf8"),
                                 name == "red")
                if name in ("red", "blue"):
                    path = self.project / ("experiment_" + name + ".csv")
                    self.assertEqual((self.project / row["inputs"] / "experiment.csv").read_bytes(), path.read_bytes())
                origins = {}
                for kind, path in (("j", "coupling/J_comparison_bally.csv"), ("noe", "noe/noe_comparison.csv"),
                                   ("ecd", "ecd/experiment_original.csv")):
                    item = sample["module_evidence"][kind]
                    has_half = (name, kind) in {("red", "noe"), ("blue", "j")}
                    own = name == kind + "only"
                    expected = own or (sharing and not has_half)
                    self.assertEqual(row["module_status"][kind], "paired_experiment" if expected else "unpaired_for_sample")
                    self.assertEqual((folder / "module_exports" / path).is_file(), expected)
                    self.assertEqual(item["origin"], "shared" if expected and not own else "sample")
                    origins[kind] = dict(status=item["status"], origin=item["origin"],
                                         hashes=item["requested_sha256"])
                checks[name] = dict(shift=status, ranking=name == "red", modules=origins)
            observed["shared" if sharing else "private"] = checks
        prediction = self.publish(prediction=True)
        row, = prediction["samples"]
        self.assertFalse(row["paired"])
        self.assertEqual(set(row["module_status"].values()), {"theory_only"})
        self.assertFalse(list((self.project / row["inputs"]).glob("*.csv")))
        self.assertFalse((self.project / row["result"] / "comparison_results.json").exists())
        observed["prediction"] = dict(shift=row["shift_status"], modules=row["module_status"], ranking=False)
        evidence("samples", observed)

    def test_automatic_assignment_is_labelled_and_colliding_names_block(self):
        (self.project / "assignments.csv").unlink()
        result = self.publish(auto=True)
        row, = result["samples"]
        self.assertEqual(row["shift_status"], "auto_sorted_unassigned")
        self.assertTrue((self.project / row["result"] / "auto_assignments.csv").is_file())
        self.assertIn("SELF-02", (self.project / row["result"] / "诊断报告.html").read_text("utf8"))
        saved = self.pointer.read_bytes()
        (self.project / "experiment_single.csv").write_bytes((self.project / "experiment.csv").read_bytes())
        with self.assertRaisesRegex(ValueError, "样品名冲突"):
            self.publish()
        self.assertEqual(self.pointer.read_bytes(), saved)
        evidence("automatic", dict(shift=row["shift_status"], collision="rejected", pointer_unchanged=True))

    def test_redraw_reuse_incomplete_pair_and_damaged_export(self):
        original = self.publish()
        version = original["version"]
        before = json.loads(self.pointer.read_bytes())
        self.assertEqual(self.publish(), original)
        viewer = RegisteredReport(self.project, "single")
        root = self.pointer.parent / version
        tables = {name: item["sha256"] for name, item in original["files"].items() if name.endswith(".csv")}
        attachments = {}
        for key, member in viewer.files.items():
            name = member.path.relative_to(root).as_posix()
            attachments[name] = hashlib.sha256(viewer.download(key).content).hexdigest()
        self.assertEqual(attachments, {name: original["files"][name]["sha256"]
                                       for name in original["attachments"].values()})
        state = self.output / "B/state.json"
        state.rename(state.with_suffix(".held"))
        with self.assertRaises(ValueError):
            self.publish()
        state.with_suffix(".held").rename(state)
        self.assertEqual(json.loads(self.pointer.read_bytes()), before)
        render = publisher._render

        def damage(*args):
            samples, reviewed = render(*args)
            (args[2] / next(iter(attachments))).write_bytes(b"invalid")
            return samples, reviewed

        with patch.object(publisher, "_render", side_effect=damage), self.assertRaises(ValueError):
            self.publish(prediction=True)
        self.assertEqual(json.loads(self.pointer.read_bytes()), before)
        resources = deepcopy(original["inputs"]["resources"])
        resources["diagnostic_report.py"] = "2" * 64
        with patch.object(publisher, "render_resources", return_value=resources):
            redraw = self.publish()
        self.assertNotEqual(redraw["version"], version)
        self.assertEqual(original["inputs"]["candidates"], redraw["inputs"]["candidates"])
        self.assertEqual(tables, {k: redraw["files"][k]["sha256"] for k in tables})
        self.assertEqual(report_store.verified(self.pointer.parent, before), original)
        self.assertTrue(viewer.preview()["files"])
        evidence("release", dict(before=before, after=json.loads(self.pointer.read_bytes()),
                                 repeated_version=version, csv_unchanged=len(tables), attachments=attachments,
                                 failures_preserved=["missing B", "attachment changed"],
                                 calls={name: call.call_count for name, call in self.calls.items()}))
