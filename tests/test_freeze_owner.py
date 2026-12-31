"""The site owner's static check only reads a disposable PBS project."""
import contextlib
import io
import json
import os
from unittest.mock import patch

import check_pbs_site
import project_console as pc
from test_portable_project import StudioProjectCase


class OwnerCheckTests(StudioProjectCase):
    def setUp(self):
        super().setUp()
        (self.project.parent / "isostat").chmod(0o755)
        self.spawn = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        source = self.project.parent / "A.sdf"
        source.write_text("""A
  Test              3D

  3  2  0  0  0  0  0  0  0  0999 V2000
    0.0000    0.0000    0.0000 O   0  0
    0.7600    0.5900    0.0000 H   0  0
   -0.7600    0.5900    0.0000 H   0  0
  1  2  1  0
  1  3  1  0
M  END
$$$$
""", encoding="ascii")
        with contextlib.redirect_stdout(io.StringIO()):
            pc.prepare(self.project, [source], task_preset="conformers_only",
                       modules={"conformer_weight": "gfn2_energy"},
                       sampling_engine="crest_gfn2_quick", openconf_enabled=False)
        self.workflow = self.project / "workflow"

    def check(self, expected, *flags):
        def snapshot():
            return {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.project.rglob("*")}

        before = snapshot()
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = check_pbs_site.main([*flags, str(self.project)])
        self.assertEqual(output.getvalue().strip(), expected)
        self.assertEqual(code, 0 if expected.startswith("PASS") else 1)
        self.assertEqual(snapshot(), before)
        self.spawn.assert_not_called()

    def test_manifest_contents_and_coverage(self):
        self.check("PASS PBS snapshot")
        index = self.project / "程序版本SHA256.json"
        original = json.loads(index.read_bytes())
        for bad in ({**original, "../private": "0" * 64}, {**original, "VERSION": "0" * 64},
                    {k: v for k, v in original.items() if k != "VERSION"}):
            index.write_text(json.dumps(bad), encoding="utf-8")
            self.check("FAIL manifest")
        (self.workflow / "nmrflow.py").write_text("raise AssertionError('private')", encoding="ascii")
        pc.manifest(self.project, self.workflow)
        self.check("FAIL manifest")

    def test_staging_path_even_with_updated_manifest(self):
        script = self.workflow / "run_nmr.pbs"
        text = script.read_text(encoding="utf-8")
        script.write_text(text.replace(str(self.workflow), "private-staging-path"), encoding="utf-8")
        pc.manifest(self.project, self.workflow)
        self.check("FAIL PBS script")

    def test_full_dft_job_cannot_pass_as_the_documented_quick_check(self):
        source = self.project.parent / "A.sdf"
        self.project = self.project.parent / "full"
        with contextlib.redirect_stdout(io.StringIO()):
            pc.prepare(self.project, [source])
        self.check("FAIL job")
        self.check("FAIL job", "--single-fast")

    def test_single_fast_is_explicit_and_capped(self):
        self.check("FAIL job", "--single-fast")
        source = self.project.parent / "A.sdf"
        for cap in (1, 2):
            self.project = self.project.parent / ("fast"+str(cap))
            with contextlib.redirect_stdout(io.StringIO()):
                pc.prepare(self.project, [source], task_preset="economy_nmr", cap=cap,
                           sampling_engine="crest_gfn2_quick", openconf_enabled=False)
            self.check("FAIL job")
            self.check("PASS PBS single-fast snapshot" if cap == 1 else "FAIL job", "--single-fast")

    def test_extra_entry_command_even_with_correct_final_line(self):
        entry = self.project / "01_submit.sh"
        contents = entry.read_text(encoding="utf-8")
        entry.write_text(contents.replace("exec ", "echo unexpected\nexec "), encoding="utf-8")
        self.check("FAIL site")

    def test_replaced_helper_even_with_updated_manifest(self):
        (self.workflow / "resources/isostat").write_bytes(b"another executable")
        pc.manifest(self.project, self.workflow)
        self.check("FAIL site")

    def test_helper_without_execute_permission(self):
        if os.name == "nt":
            with patch("os.access", return_value=False):
                self.check("FAIL site")
        else:
            (self.workflow / "resources/isostat").chmod(0o644)
            self.check("FAIL site")

    def test_frozen_site_and_job_drift(self):
        config = self.workflow / "config/cluster.json"
        original = config.read_bytes()
        site = json.loads(original)
        site["scheduler"]["extra_qsub_args"] = ["-q", "private-queue"]
        config.write_text(json.dumps(site), encoding="utf-8")
        pc.manifest(self.project, self.workflow)
        self.check("FAIL site")
        config.write_bytes(original)
        pc.manifest(self.project, self.workflow)
        job = self.project / "job.json"
        job.write_text(json.dumps(dict(json.loads(job.read_bytes()), cores=1)), encoding="utf-8")
        self.check("FAIL job")

    def test_node_resource_requires_one_node_and_the_exact_core_count(self):
        original = json.loads((self.source / "config/cluster.json").read_bytes())
        for request in ("nodes=1:ppn={{cores}}", "nodes=2:ppn={cores}", "nodes=1:ppn={cores}0"):
            with self.subTest(request=request):
                original["scheduler"]["node_resource"] = request
                for directory in (self.source, self.workflow):
                    config = directory / "config/cluster.json"
                    config.write_text(json.dumps(original), encoding="utf-8")
                pc.manifest(self.project, self.workflow)
                self.check("FAIL scheduler arguments")
