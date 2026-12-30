"""Offline consistency check for a freshly prepared PBS project. See docs/pbs-site-check.md."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cluster_config
import nmrflow
import project_console as pc
from project_staging import require_pbs_project
from runtime_files import _read_member, runtime_paths
from task_requirements import quick_conformers


def require(condition):
    if not condition:
        raise ValueError


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def files(folder):
    require(not folder.is_symlink() and not folder.is_junction())
    for path in folder.iterdir():
        require(not path.is_symlink() and not path.is_junction())
        if path.is_dir():
            yield from files(path)
        else:
            yield path


def text(root, name):
    return _read_member(root, name).decode("utf-8").replace("\r\n", "\n")


def check_manifest(project, workflow):
    # Only open names from the trusted inventory, never paths supplied by JSON.
    recorded = json.loads(text(project, "程序版本SHA256.json"), object_pairs_hook=unique)
    runtime = runtime_paths(pbs=True)
    expected = runtime | {"config/cluster.json", "cluster_runtime.sh",
                          *("resources/" + name for name in cluster_config.EXTERNAL_RESOURCES)}
    require({p.relative_to(workflow).as_posix() for p in files(workflow)} == expected)
    actual = {str(Path(name)): hashlib.sha256(_read_member(workflow, name)).hexdigest()
              for name in expected}
    require(actual == recorded)
    for name in runtime - {"run_nmr.pbs"}:
        require(actual[str(Path(name))] == hashlib.sha256(_read_member(pc.ROOT, name)).hexdigest())


def main(argv, *, registered_config=None):
    single_fast = len(argv) == 2 and argv[0] == "--single-fast"
    if not single_fast and len(argv) != 1:
        print("Usage: python -I -B tests/check_pbs_site.py [--single-fast] PROJECT")
        return 2
    stage = "project"
    try:
        project = Path(argv[-1]).resolve(strict=True)
        workflow = project / "workflow"
        require(not any(c in str(project) for c in ", \n\r"))
        stage = "manifest"
        check_manifest(project, workflow)
        stage = "PBS script"
        template = (pc.ROOT / "run_nmr.pbs").read_text(encoding="utf-8")
        script = text(workflow, "run_nmr.pbs")
        require(script == pc.render_pbs(template, project))
        homes = [shlex.split(line) for line in script.splitlines() if line.startswith("readonly WORKFLOW_HOME=")]
        require(homes == [["readonly", "WORKFLOW_HOME=" + str(workflow)]])
        stage = "site"
        site = cluster_config.load_site(registered_config or pc.ROOT / "config/cluster.json")
        for name in cluster_config.EXTERNAL_RESOURCES:
            require(_read_member(workflow, "resources/" + name)
                    == _read_member(Path(site["resource_bundle"]), name))
            require(os.access(workflow / "resources" / name, os.X_OK))
        require(json.loads(text(workflow, "config/cluster.json"), object_pairs_hook=unique) == site)
        require(text(workflow, "cluster_runtime.sh") == cluster_config.runtime_text(site))
        for name, entry in pc.entry_scripts(site["python"]):
            require(text(project, name) == entry)
        stage = "job"
        job = json.loads(text(project, "job.json"), object_pairs_hook=unique)
        require_pbs_project(project)
        nmrflow.validate_config(job)
        require(not job.get("allow_local_compute") and job["software"] == site["software"])
        require(text(project, "project.ini") == pc.settings_text(job))
        require(len(job["candidates"]) == 1 and job["charge"] == 0 and job["multiplicity"] == 1)
        modules = job["modules"]
        if single_fast:
            require(modules["base"] == "nmr" and modules["conformer_weight"] == "free_energy")
            require(job["methods"] == ["NMR_fast"] and job["max_conformers"] == 1)
            require(job["opt_engine"] == "orca_b97_3c" and job["opt_solvation"] == "none")
            require(job["solvent"] == "chloroform" and job["sampling_solvation"] == "alpb")
            require(not any(modules[name] for name in ("coupling", "ecd", "dp5", "ann_pra")))
            require(job.get("hbond_profile", "off") == "off")
        else:
            require(quick_conformers(modules))
        require(job["sampling_engine"] == "crest_gfn2_quick")
        require(job["openconf"]["enabled"] is False)
        for candidate in job["candidates"]:
            path = Path(candidate["input"])
            require(path.parent == Path("inputs") and path.stem == candidate["id"] and path.suffix.lower() == ".sdf")
            require(_read_member(project, path))
        stage = "scheduler arguments"
        args = cluster_config.scheduler_arguments(site, job)
        require(args[:3] == ["-q", "pub_cpu", "-l"] and args.count("-q") == 1)
        require(args[3] in (f'nodes=1:ppn={job["cores"]}', f'select=1:ncpus={job["cores"]}'))
        require(args[4:6] == ["-l", "walltime=" + site["scheduler"]["walltime"]])
        require(args[6:] == site["scheduler"]["extra_qsub_args"])
        require(not any(arg.startswith(("-l", "-q")) for arg in args[6:]))
        require(all(arg and "mem=" not in arg.lower() for arg in args))
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RuntimeError):
        # Site exceptions can include hostnames, private paths and account identifiers.
        print("FAIL " + stage)
        return 1
    print("PASS PBS single-fast snapshot" if single_fast else "PASS PBS snapshot")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
