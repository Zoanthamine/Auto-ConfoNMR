"""T23. Run the V5 single-candidate path with fixture outputs at the tool boundary."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

from rdkit import Chem

import nmrflow
import workflow_lock as gates
import sampling
from local_ledger import Conflict
from approved_worker import run_frozen
from test_freeze_local import LocalCase, snapshot


class ManagedV5Tests(LocalCase):
    def setUp(self):
        original = nmrflow.run_candidate
        self.openconf = sampling.openconf_candidates
        self.orca = nmrflow.run_orca
        super().setUp()
        _, receipt = self.create(edits=dict(task_preset="conformers_only", modules=dict(conformer_weight="gfn2_energy")))
        self.freeze_id = receipt["freeze_id"]
        self.config = self.project / "job.json"
        self.output = self.project / "过程文件"
        self.workflow = self.project / "workflow"
        self.guard = self.output / ".workflow.guard_cand_A"
        self.events = []
        self.enterContext(patch.dict(os.environ, {"NMR_PROJECT_DIR": str(self.project)}, clear=True))
        self.enterContext(patch.object(nmrflow, "run_candidate", original))
        self.enterContext(patch("project_views.refresh_from_env", side_effect=AssertionError("shared refresh")))
        self.enterContext(patch("project_views.event", side_effect=AssertionError("shared log")))
        self.enterContext(patch("project_console.automatic_post", side_effect=AssertionError("post")))
        self.enterContext(patch("nmrflow._export_results", side_effect=AssertionError("export")))
        self.enterContext(patch("nmrflow.run_orca", side_effect=AssertionError("ORCA")))
        self.enterContext(patch("sampling.openconf_candidates", return_value=([], {"enabled": False})))

    def event(self, kind, **details):
        self.events.append((kind, details))

    def entry(self, candidate="A"):
        run_frozen(self.config, candidate, self.event, freeze_id=self.freeze_id)

    def test_single_candidate_quick_uses_frozen_helper_and_private_events(self):
        mol = Chem.MolFromMolFile(str(self.project / "inputs/A.sdf"), removeHs=False)
        xyz = Chem.MolToXYZBlock(mol).splitlines()
        xyz[1] = "-1.0000"
        frame = "\n".join(xyz) + "\n"
        software = self.site["software"]
        helper = self.workflow / "resources/isostat"

        def tool(argv, *, cwd, stdout, env=None, **kwargs):
            self.assertFalse(any(k.startswith("PBS_") for k in (os.environ if env is None else env)))
            self.assertTrue((self.guard / "owner.json").is_file())
            self.assertFalse((self.output / ".workflow.guard_cand_B").exists())
            folder = Path(cwd)
            self.assertTrue(folder.is_relative_to(self.output / "A"))
            if argv[0] == software["obabel"]:
                (folder / argv[argv.index("-O") + 1]).write_text(frame)
            elif argv[0] == software["crest"]:
                stdout.write(b"CREST terminated normally\n")
                name = "crest_ensemble.xyz" if "-mdopt" in argv else "crest_conformers.xyz"
                (folder / name).write_text(frame)
            else:
                self.assertEqual(Path(argv[0]), helper)
                (folder / "cluster.xyz").write_text(frame)
            return subprocess.CompletedProcess(argv, 0)

        root = nmrflow.ROOT
        with patch("subprocess.run", side_effect=tool) as tools:
            self.entry()
        self.assertEqual(nmrflow.ROOT, root)
        self.assertEqual([kind for kind, _ in self.events], ["started", "finished"] * tools.call_count)
        self.assertEqual([row["argv"] for _, row in self.events[::2]], [c.args[0] for c in tools.call_args_list])
        self.assertTrue(all(row["returncode"] == 0 for _, row in self.events[1::2]))
        self.assertEqual(self.events[-1][1]["argv"][0], str(helper))
        self.assertFalse(self.guard.exists())
        self.assertFalse((self.output / "B").exists())
        state = json.loads((self.output / "A/state.json").read_bytes())
        self.assertEqual(state["identity"]["resources_sha256"]["isostat"], nmrflow.digest(helper))
        result = json.loads((self.output / "A/conformers.json").read_bytes())
        self.assertEqual(result["weight_model"], "gfn2_electronic_energy")
        self.assertEqual(result["dft_selected"], 0)

    def test_unmanaged_cli_execute_and_sampling_stay_closed(self):
        cfg = json.loads(self.config.read_bytes())
        cfg["allow_local_compute"] = True
        with patch.object(sys, "argv", ["nmrflow.py", "run", str(self.config), "--candidate", "A"]):
            with self.assertRaisesRegex(ValueError, "local"):
                nmrflow.main()
        with self.assertRaisesRegex(ValueError, "local"):
            nmrflow.execute("run", cfg, self.output, self.project, candidate_id="A")
        with self.assertRaisesRegex(ValueError, "allocation"):
            sampling.sample(self.project / "inputs/A.sdf", cfg, self.root / "unmanaged")

    def test_never_reclaim_a_guard_even_if_its_pid_disappeared(self):
        self.guard.mkdir(parents=True)
        (self.guard / "owner.json").write_text('{"pid":42}')
        before = snapshot(self.output)
        with patch.object(gates, "reclaim_stale_guard", side_effect=AssertionError("reclaim")):
            with self.assertRaises(ValueError):
                self.entry()
        self.assertEqual(snapshot(self.output), before)

    def test_preserve_existing_candidate_even_without_a_guard(self):
        run = self.output / "A"
        run.mkdir(parents=True)
        (run / "old").touch()
        with self.assertRaises(ValueError):
            self.entry()
        self.assertEqual(snapshot(run), {"old": b""})

    def test_never_open_an_existing_lock_file_for_a_new_attempt(self):
        self.output.mkdir(exist_ok=True)
        lock = self.output / (self.guard.name + ".lock")
        lock.write_bytes(b"retained")
        with self.assertRaises((ValueError, FileExistsError)):
            self.entry()
        self.assertEqual(lock.read_bytes(), b"retained")
        self.assertFalse((self.output / "A").exists())

    def test_reject_unknown_candidate_pbs_and_unfrozen_job(self):
        with self.assertRaises(ValueError):
            self.entry("A,B")
        with self.assertRaises(ValueError):
            self.entry("unknown")
        with patch.dict(os.environ, {"PBS_JOBID": "fake"}), self.assertRaises(ValueError):
            self.entry()
        (self.project / "local-freeze.json").unlink()
        with self.assertRaises(ValueError):
            self.entry()
        self.assertFalse((self.output / "A").exists())

    def test_recheck_approved_identity_and_exact_bytes_before_locking(self):
        with self.assertRaises(ValueError):
            run_frozen(self.config, "A", self.event, freeze_id="f" * 64)
        for name in ("job.json", "inputs/A.sdf", "workflow/resources/isostat"):
            with self.subTest(name=name):
                path = self.project / name
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaises(ValueError):
                    self.entry()
                path.write_bytes(original)
                self.assertFalse((self.output / "A").exists())

    def test_failed_tool_reports_code_and_does_not_leak_allocation(self):
        root = nmrflow.ROOT
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 7)):
            with self.assertRaisesRegex(ValueError, "Command failed"):
                self.entry()
        self.assertEqual([kind for kind, _ in self.events], ["started", "finished"])
        self.assertEqual(self.events[-1][1]["returncode"], 7)
        self.assertEqual(nmrflow.ROOT, root)
        cfg = json.loads(self.config.read_bytes())
        with self.assertRaisesRegex(ValueError, "allocation"):
            sampling.sample(self.project / "inputs/A.sdf", cfg, self.output / "A/sampling")

    def reject_late_change(self, tool):
        def late(candidate, cfg, run, config_dir):
            tool.write_bytes(b"changed after entry")
            nmrflow.command([tool], run, run / "late.log")

        with patch("nmrflow.run_candidate", late), self.assertRaises(ValueError):
            self.entry()
        self.assertEqual(self.events, [])

    def test_guard_isostat_again_after_long_sampling(self):
        self.reject_late_change(self.workflow / "resources/isostat")

    def test_guard_site_tool_again_after_long_sampling(self):
        self.reject_late_change(Path(self.site["software"]["crest"]))

    def test_managed_orca_uses_the_exact_probe_environment(self):
        self.project = self.root / "refine"
        self.config = self.project / "job.json"
        _, receipt = self.create()
        self.freeze_id = receipt["freeze_id"]
        env = {"PATH": "approved", "LD_LIBRARY_PATH": "approved"}

        def stage(candidate, cfg, run, config_dir):
            self.orca(cfg, run / "trial.inp", run, run / "trial.log")

        with (patch("nmrflow.run_candidate", stage),
              patch("site_probes.orca_environment", return_value=env) as probe,
              patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as tool):
            self.entry()
        probe.assert_called_once()
        self.assertEqual(tool.call_args.kwargs["env"], env)

    def openconf_stage(self, candidate, cfg, run, config_dir):
        work = run / "sampling"
        work.mkdir(parents=True)
        module = SimpleNamespace(generate_conformers=None, preset_config=None)
        ref = {"mol": SimpleNamespace(ToBinary=lambda: b"fixture")}
        with patch.dict(sys.modules, openconf=module), patch("sampling._load_rdkit_ref_mol", return_value=ref):
            self.openconf(Path(candidate["input"]), None, [["C", 0, 0, 0]], cfg, work)

    def test_openconf_is_isolated_reported_and_redacted_even_on_failure(self):
        failed = subprocess.CompletedProcess([], 7, stdout="", stderr="fixture")
        with patch("nmrflow.run_candidate", self.openconf_stage), patch("subprocess.run", return_value=failed) as tool:
            self.entry()
        self.assertEqual(tool.call_args.args[0][1], "-IB")
        self.assertEqual(tool.call_args.kwargs["cwd"], self.output / "A/sampling")
        self.assertEqual([kind for kind, _ in self.events], ["started", "finished"])
        self.assertEqual(self.events[-1][1]["returncode"], 7)
        self.assertNotIn("from openconf import", json.dumps(self.events))
        report = json.loads((self.output / "A/sampling/openconf_report.json").read_bytes())
        self.assertEqual(report["status"], "fallback_to_crest")

    def test_openconf_timeout_does_not_publish_inline_program(self):
        timeout = subprocess.TimeoutExpired(["-c", sampling._OPENCONF_SUBPROCESS_SCRIPT], 300)
        with patch("nmrflow.run_candidate", self.openconf_stage), patch("subprocess.run", side_effect=timeout):
            self.entry()
        self.assertEqual([kind for kind, _ in self.events], ["started", "finished"])
        self.assertEqual(self.events[-1][1]["error"], "TimeoutExpired")
        report = (self.output / "A/sampling/openconf_report.json").read_text(encoding="utf-8")
        self.assertNotIn("from openconf import", report + json.dumps(self.events))

    def test_openconf_authorization_errors_never_allow_fallback(self):
        def deny(kind, **values):
            raise Conflict("lost authorization")

        with (patch("nmrflow.run_candidate", self.openconf_stage),
              patch("subprocess.run", side_effect=AssertionError("unexpected call")) as tool,
              self.assertRaisesRegex(Conflict, "lost authorization")):
            run_frozen(self.config, "A", deny, freeze_id=self.freeze_id)
        tool.assert_not_called()
        self.assertFalse((self.output / "A/sampling/openconf_report.json").exists())

    def test_openconf_event_io_failure_never_allows_fallback(self):
        def fail_finish(kind, **values):
            if kind == "finished":
                raise OSError("lost ledger")

        failed = subprocess.CompletedProcess([], 7, stdout="", stderr="fixture")
        with (patch("nmrflow.run_candidate", self.openconf_stage),
              patch("subprocess.run", return_value=failed),
              self.assertRaisesRegex(OSError, "lost ledger")):
            run_frozen(self.config, "A", fail_finish, freeze_id=self.freeze_id)
