#!/usr/bin/env python3
"""Collect exactly one approved second-round profile inside a Linux PBS job."""
import argparse
from contextlib import redirect_stdout
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    # -I leaves the script directory off sys.path. Use the staged probe, never cwd.
    sys.path.insert(0, str(HERE))

import bench
import nodeinfo
import observe


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest="mode", required=True)
    for name in ("live", "pool", "xtb", "freq"):
        mode = modes.add_parser(name, allow_abbrev=False)
        mode.add_argument("--out", type=Path, required=True, help="Fresh directory outside the project")
        mode.add_argument("--label", choices=("slow", "normal", "unknown"), default="unknown")
        if name == "live":
            mode.add_argument("--pid", type=int, required=True, help="Known nmrflow run PID in this job")
            mode.add_argument("--interval", type=float, default=2.)
            mode.add_argument("--samples", type=int, default=1800)
            mode.add_argument("--detail", action="store_true",
                              help="Include bounded handoff checks, Torch mapping and ORCA log markers")
            mode.add_argument("--position", choices=("first", "later", "only", "unknown"), default="unknown")
            continue
        mode.add_argument("--cores", type=int, required=True)
        if name == "pool":
            continue
        mode.add_argument("--xyz", type=Path, required=True)
        mode.add_argument("--work", type=Path, required=True)
        mode.add_argument("--other-work", type=Path)
        tests = ["repeat", "scale", "storage"]
        if name == "xtb":
            tests.append("logs")
            mode.add_argument("--xtb", type=Path, required=True)
            mode.add_argument("--op", choices=("opt", "alpb", "gas", "sph"), required=True)
            mode.add_argument("--solvent")
        else:
            mode.add_argument("--orca", type=Path, required=True)
            mode.add_argument("--openmpi", type=Path, required=True)
            mode.add_argument("--maxcore", type=int, required=True)
        mode.add_argument("--test", choices=tests, default="repeat")
    args = parser.parse_args(argv)
    if args.mode == "live":
        if (args.pid <= 0 or args.pid == os.getpid() or not math.isfinite(args.interval)
                or not 1 <= args.interval <= 86400 or args.samples < 1):
            parser.error("Need another positive PID, interval 1..86400 seconds and a positive sample count")
    elif args.cores < 2:
        parser.error("Controls require at least two allocated cores")
    if args.mode in ("xtb", "freq"):
        if (args.test == "storage") != bool(args.other_work):
            parser.error("Only storage requires --other-work")
        if args.mode == "xtb" and (args.op in ("opt", "alpb")) != (args.solvent is not None):
            parser.error("Specify --solvent exactly for opt or alpb")
    return args


def outside_project(path):
    target = path.resolve()
    if os.environ.get("NMR_PROJECT_DIR") and target.is_relative_to(Path(os.environ["NMR_PROJECT_DIR"]).resolve()):
        raise ValueError("Keep diagnostics outside the project")
    for folder in (target, *target.parents):
        if any((folder / name).is_file() for name in ("job.json", "job_compute.json")):
            raise ValueError("Choose a working or output directory outside the project")


def benchmark(args):
    # One test cycle. Never inherit bench.py's default four-run scale experiment.
    options = ["--cores", str(args.cores), "--work", str(args.work), "--xyz", str(args.xyz),
               "--test", args.test, "--cycles", "1"]
    if args.other_work:
        options += ["--other-work", str(args.other_work)]
    if args.mode == "xtb":
        options += ["--op", args.op, "--xtb", str(args.xtb)]
        if args.solvent is not None:
            options += ["--solvent", args.solvent]
    else:
        options += ["--op", "freq", "--orca", str(args.orca), "--openmpi", str(args.openmpi),
                    "--maxcore", str(args.maxcore)]
    return bench.main(options)


def capture(args, stream):
    if args.mode == "pool":
        # Keep the site's trusted ML wrapper and its PYTHONPATH. Only the separate
        # control child gets the requested OMP setting. The live job is untouched.
        python = os.getenv("ACN_PYTHON") or os.getenv("CONFONMR_PYTHON") or sys.executable
        cmd = [python, "-B", str(HERE / "poolcheck.py"), "--cores", str(args.cores)]
        subprocess.run(cmd, env=dict(os.environ, OMP_NUM_THREADS=str(args.cores)),
                       stdout=stream, stdin=subprocess.DEVNULL, check=True)
        return
    with redirect_stdout(stream):
        if args.mode == "live":
            observe.observe(args.pid, args.interval, args.samples, detail=args.detail)
        elif benchmark(args) != 0:
            raise ValueError("Benchmark failed")


def inspect_output(args, path):
    """Validate completeness in bounded memory before publishing any return list."""
    digest = hashlib.sha256()
    count = mpi_samples = 0
    mpi_complete = log_samples = log_gaps = pulses = 0
    max_scan = 0.
    torch_seen = None
    stages, handoff_stages = set(), set()
    phases = []
    runs = 0
    expected_runs = 1 if getattr(args, "test", None) == "repeat" else 4
    with path.open("rb") as stream:
        for line in stream:
            digest.update(line)
            row = json.loads(line)
            count += 1
            if args.mode == "live":
                if row["sample"] != count or not row["processes"] or count > args.samples:
                    raise ValueError("Incomplete live sample")
                stages.update(r["stage"] for r in row["processes"] if r["stage"] != "other")
                mpi_samples += int("orca_mpi" in row["by_role"])
                mpi_complete += int(row["by_role"].get("orca_mpi", {}).get("rank_coverage") == "complete")
                max_scan = max(max_scan, row.get("scan_s", 0.))
                handoff = row.get("handoff", {})
                pulses += handoff.get("extra_checks", 0)
                for event in handoff.get("events", []):
                    if torch_seen is None and event.get("torch_mapping") == "seen":
                        torch_seen = count
                    stage = event.get("child", {}).get("stage")
                    if stage and stage != "other":
                        handoff_stages.add(stage)
                for entry in row["processes"]:
                    log = entry.get("orca_progress")
                    if log:
                        log_samples += int(log["status"] != "unavailable")
                        log_gaps += int(log["status"] in ("gap", "unavailable") or bool(log["skipped_bytes"])
                                        or any(e["event"] == "truncated" for e in log.get("events", [])))
            elif count == 1:
                schema = "acn-pool-1" if args.mode == "pool" else "acn-bench-1"
                if row["schema"] != schema or row["local"] is not False or row["cores"] != args.cores:
                    raise ValueError("Unexpected control header")
            elif args.mode == "pool":
                phases.append(row["phase"])
            elif row["record"] == "run":
                runs += 1
                if row["index"] != runs or row["ok"] is not True:
                    raise ValueError("Unsuccessful control")
    if not count:
        raise ValueError("No records")
    result = dict(records=count, data_sha256=digest.hexdigest())
    if args.mode == "live":
        result.update(interval_s=args.interval, samples_requested=args.samples, position=args.position,
                      stages_seen=sorted(stages), samples_with_mpi=mpi_samples,
                      samples_with_full_rank_set=mpi_complete, max_scan_s=max_scan,
                      ended_before_limit=count < args.samples)
        if args.detail:
            result["detail"] = dict(extra_checks=pulses, handoff_stages=sorted(handoff_stages),
                                    first_torch_mapping_sample=torch_seen,
                                    orca_log_samples=log_samples, orca_log_gaps=log_gaps)
    elif args.mode == "pool":
        if phases != ["entry", "numpy", "torch_import", "pass1_set_threads", "pass1_forward",
                      "pass1_released", "pass2_entry", "pass2_set_threads", "pass2_forward", "pass2_released"]:
            raise ValueError("Incomplete pool control")
        result.update(cores=args.cores)
    else:
        if row["record"] != "summary" or runs != expected_runs or count != 2 * runs + 2:
            raise ValueError("Incomplete benchmark")
        result.update(cores=args.cores, test=args.test, runs=runs, op=getattr(args, "op", "freq"))
    return result


def collect(args):
    if sys.platform != "linux":
        raise ValueError("Linux PBS only")
    info = nodeinfo.snapshot()
    if not os.getenv("PBS_JOBID") or info["pbs_hosts"] != 1 or info["pbs_matches_node"] is not True:
        raise ValueError("Need a matching single-node PBS allocation")
    if args.mode != "live":
        bench.limits(info, args.cores, False)
    outside_project(args.out)
    if args.mode in ("xtb", "freq"):
        outside_project(args.work)
        if args.other_work:
            outside_project(args.other_work)
    out = args.out
    out.mkdir(mode=0o700)
    filename = args.mode + ".jsonl"
    temp = out / (filename + ".partial")
    started = time.time()
    start_clock, start_cpu = time.perf_counter(), time.process_time()
    with temp.open("x", encoding="utf-8", newline="\n") as stream:
        capture(args, stream)
    ended = time.time()
    wall, cpu = time.perf_counter() - start_clock, time.process_time() - start_cpu
    result = dict(schema="acn-field-result-1", mode=args.mode, label=args.label,
                  started_unix_s=round(started, 3), ended_unix_s=round(ended, 3),
                  review_for_return=["field.json", filename], **inspect_output(args, temp))
    if args.mode == "live":
        result.update(observer_cpu_s=round(cpu, 6), capture_s=round(wall, 6),
                      observer_one_core_pct=round(100 * cpu / wall, 4) if wall > 0 else None)
    temp.rename(out / filename)
    marker = out / "field.json.partial"
    marker.write_text(json.dumps(result, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    marker.rename(out / "field.json")
    return result


def main(argv=None):
    args = arguments(argv)
    try:
        result = collect(args)
    except (OSError, ValueError, IndexError, KeyError, AttributeError, TypeError,
            RuntimeError, OverflowError, subprocess.SubprocessError) as exc:
        print("No return list. Check PBS allocation, target, output and local diagnostics:", exc,
              file=sys.stderr)
        return 1
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
