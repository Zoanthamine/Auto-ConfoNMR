#!/usr/bin/env python3
"""Run a bounded same-input diagnostic in an existing single-node Linux allocation."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import nodeinfo
from probe import parse_log, ratio, sample_text, stats, token


def emit(**row):
    print(json.dumps(row, sort_keys=True, allow_nan=False), flush=True)


def geometry(path):
    lines = path.read_text(encoding="ascii").splitlines()
    n = int(lines[0])
    if n < 1 or len(lines) != n + 2:
        raise ValueError("Need exactly one XYZ frame")
    body = []
    for line in lines[2:]:
        fields = line.split()
        if (len(fields) != 4 or not re.fullmatch("[A-Z][a-z]?", fields[0])
                or not all(math.isfinite(float(x)) for x in fields[1:])):
            raise ValueError("Invalid atom or coordinates")
        body.append(" ".join(fields))
    return n, "\n".join(body) + "\n"


def plan(test, cores, cycles):
    a, b = {
        "scale": ((1, "direct", 0), (cores, "direct", 0)),
        "logs": ((cores, "direct", 0), (cores, "mirror", 0)),
        "storage": ((cores, "direct", 0), (cores, "direct", 1)),
        "repeat": ((cores, "direct", 0), None),
    }[test]
    return ([("A", a), ("B", b), ("B", b), ("A", a)] if b else [("A", a)]) * cycles


def setup(args, tool, folder, n, body, threads):
    env = dict(os.environ, OMP_NUM_THREADS=str(threads), MKL_NUM_THREADS="1",
               OPENBLAS_NUM_THREADS="1")
    if tool == "xtb":
        env.update(LC_ALL="C", CREST_EXTXYZ="0", OMP_STACKSIZE="512M")
        (folder/"s.xyz").write_text(f"{n}\nfixed\n{body}", encoding="ascii")
        extra = {"opt": ["--opt", "normal"], "sph": ["--bhess", "normal"],
                 "gas": [], "alpb": []}[args.op]
        solvent = ["--alpb", args.solvent] if args.op in ("opt","alpb") else []
        return [str(args.xtb), "s.xyz", "--gfn", "2", *extra, "--chrg", "0",
                "--uhf", "0", "--norestart", "-P", str(threads), *solvent], env
    env.update(OMP_NUM_THREADS="1", OMPI_MCA_btl="self,vader,tcp",
               PATH=f"{args.openmpi}/bin:{args.orca.parent}:/usr/bin:/bin",
               LD_LIBRARY_PATH=f"{args.openmpi}/lib:{args.orca.parent}:" + env.get("LD_LIBRARY_PATH", ""))
    env.setdefault("OMP_STACKSIZE", "4G")
    pal = f"%pal nprocs {threads} end\n" if threads > 1 else ""
    deck = f"! B97-3c Freq miniprint nopop\n%maxcore {args.maxcore}\n{pal}* xyz 0 1\n{body}*\n"
    (folder/"freq.inp").write_text(deck, encoding="ascii")
    return [str(args.orca), "freq.inp"], env


def execute(argv, folder, env, mode, log):
    # Both variants drain output. Mirror models two flushed file sinks but
    # does not simulate scheduler spooling, qstat, locking or report generation.
    with log.open("wb") as out:
        if mode == "direct":
            return subprocess.run(argv, cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                  stdout=out, stderr=subprocess.STDOUT).returncode
        with (folder/"second.log").open("wb") as mirror, subprocess.Popen(
                argv, cwd=folder, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
            for data in iter(lambda: child.stdout.read1(65536), b""):
                out.write(data)
                out.flush()
                mirror.write(data)
                mirror.flush()
            return child.wait()


def completed(folder, op):
    """Exclude premature exits. These checks do not qualify scientific results."""
    markers = {"sph": b"Biased Numerical Hessian", "opt": b"GEOMETRY OPTIMIZATION CONVERGED",
               "freq": b"VIBRATIONAL FREQUENCIES", "gas": b"TOTAL ENERGY", "alpb": b"TOTAL ENERGY"}
    required = {"sph": ("xtbopt.xyz", "vibspectrum"), "opt": ("xtbopt.xyz",), "freq": ("freq.hess",)}
    if not all((folder/k).is_file() and (folder/k).stat().st_size > 0 for k in required.get(op, ())):
        return False
    with (folder/"run.log").open("rb") as f:
        return any(markers[op].upper() in line.upper() for line in f)


def measure(args, tool, folder, n, body, threads, mode):
    import resource
    argv, env = setup(args, tool, folder, n, body, threads)
    log = folder/"run.log"
    before = nodeinfo.snapshot()
    initial = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic()
    code = execute(argv, folder, env, mode, log)
    elapsed = time.monotonic() - start
    final = resource.getrusage(resource.RUSAGE_CHILDREN)
    after = nodeinfo.snapshot()
    cpu = final.ru_utime - initial.ru_utime + final.ru_stime - initial.ru_stime
    fields = parse_log(sample_text(log), tool)
    if tool == "xtb":
        threads_ok = fields.get("thread_reports") == [threads] and not fields.get("invalid_thread_report")
        version_ok = fields.get("version") == "6.6.1"
    else:
        threads_ok = None  # A declared rank count does not measure active CPUs.
        reports = fields.get("mpi_reports")
        fields["mpi_report_ok"] = reports == [threads] if reports else None
        version_ok = fields.get("version") == "7.0.0"
    output_ok = completed(folder, args.op)
    ok = (code == 0 and output_ok and fields.get("normal") and version_ok
          and threads_ok is not False and fields.get("mpi_report_ok") is not False)
    return dict(returncode=code, ok=bool(ok), output_ok=output_ok, version_ok=version_ok, threads_ok=threads_ok,
                wall_s=round(elapsed, 6), waited_cpu_s=round(cpu, 6),
                waited_cpu_wall=ratio(cpu, elapsed), log_bytes=log.stat().st_size,
                major_faults=final.ru_majflt-initial.ru_majflt,
                involuntary_switches=final.ru_nivcsw-initial.ru_nivcsw,
                cpu_mhz_before=before["cpu_mhz_avg"], cpu_mhz_after=after["cpu_mhz_avg"],
                load1=after["load1"], mem_available_bytes=after["mem_available_bytes"],
                memory_current_bytes=after["memory_current_bytes"],
                counters_delta=nodeinfo.delta(before, after), **fields)


def summary(rows, test, cores):
    result = {}
    for label in ("A", "B"):
        valid = [r for r in rows if r["arm"] == label and r["ok"]]
        if valid:
            result[label] = dict(wall_s=stats(r["wall_s"] for r in valid),
                                 engine_s=stats(r.get("engine_wall_s") for r in valid))
    if not all(r["ok"] for r in rows) or not {"A", "B"} <= result.keys():
        return result
    a, b = (result[k]["wall_s"]["p50"] for k in ("A", "B"))
    if test == "scale":
        result.update(speedup_1_over_N=ratio(a, b), parallel_efficiency=ratio(a, b*cores))
    else:
        result.update(wall_B_over_A=ratio(b, a))
    return result


def binary_id(path):
    dig = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024*1024), b""):
            dig.update(block)
    return dig.hexdigest()[:20]


def limits(info, cores, local):
    if local:
        if os.getenv("PBS_JOBID") or os.getenv("PBS_NODEFILE"):
            raise ValueError("Remove --local in PBS")
        if not info["affinity_cpus"] or cores > info["affinity_cpus"]:
            raise ValueError("Local core count above affinity")
    elif not (os.getenv("PBS_JOBID") and info["pbs_hosts"] == 1
              and info["pbs_matches_node"] and (info["pbs_slots"] or 0) >= cores):
        raise ValueError("Need PBS job, one matching node and sufficient PBS_NODEFILE slots")
    return [k for k in ("affinity_cpus", "physical_cores", "quota_cores")
            if info[k] is not None and info[k] < cores]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--xyz", required=True, type=Path)
    p.add_argument("--cores", required=True, type=int)
    p.add_argument("--work", required=True, type=Path)
    p.add_argument("--other-work", type=Path)
    p.add_argument("--op", choices=("gas","alpb","opt","sph","freq"), required=True)
    p.add_argument("--xtb", type=Path)
    p.add_argument("--solvent", default="chcl3")
    p.add_argument("--orca", type=Path)
    p.add_argument("--openmpi", type=Path)
    p.add_argument("--maxcore", type=int, default=3000)
    p.add_argument("--test", choices=("scale","logs","storage","repeat"), default="scale")
    p.add_argument("--cycles", type=int, default=1)
    p.add_argument("--local", action="store_true", help="Off-cluster Linux smoke tests only")
    args = p.parse_args(argv)
    if args.cores < 2 or not (1 <= args.cycles <= 100) or args.maxcore < 1:
        p.error("Require at least two cores, positive MaxCore and 1..100 cycles")
    if not re.fullmatch("[a-zA-Z0-9._-]+", args.solvent) or args.solvent.startswith("-"):
        p.error("Invalid ALPB solvent")
    tool = "orca" if args.op == "freq" else "xtb"
    exe = args.orca if tool == "orca" else args.xtb
    if not exe or not exe.is_absolute() or not exe.is_file() or not os.access(exe, os.X_OK):
        p.error("Specify an absolute --xtb or --orca executable")
    if tool == "orca" and (not args.openmpi or not args.openmpi.is_absolute()
                           or not (args.openmpi/"bin/mpirun").is_file() or args.test == "logs"):
        p.error("ORCA needs --openmpi /absolute/prefix and uses direct logging only")
    work = [args.work]
    if args.test == "storage":
        if not args.other_work or args.other_work.resolve() == args.work.resolve():
            p.error("Specify a separate --other-work for the storage comparison")
        work.append(args.other_work)
    if not all(w.is_dir() for w in work):
        p.error("Create working directories first")
    import resource
    info = nodeinfo.snapshot()
    warnings = limits(info, args.cores, args.local)
    n, body = geometry(args.xyz)
    schedule = plan(args.test, args.cores, args.cycles)
    soft = resource.getrlimit(resource.RLIMIT_STACK)[0]
    emit(record="header", schema="acn-bench-1", node=info, local=args.local, warnings=warnings,
         tool=tool, op=args.op, case=token(body.encode()), binary=binary_id(exe),
         atoms=n, cores=args.cores, stack_soft=soft, test=args.test, runs=len(schedule),
         maxcore=args.maxcore if tool == "orca" else None,
         solvent_id=token(args.solvent.encode()) if args.op in ("alpb", "opt") else None,
         same_device=(work[0].stat().st_dev == work[1].stat().st_dev if len(work) == 2 else None),
         inherited_flags=[k for k in ("OMP_PROC_BIND","OMP_PLACES","OMP_DYNAMIC","OMP_THREAD_LIMIT",
                          "OMP_WAIT_POLICY","GOMP_CPU_AFFINITY","KMP_AFFINITY","KMP_BLOCKTIME",
                          "MKL_DYNAMIC","OMP_MAX_ACTIVE_LEVELS","OMP_NESTED","OMP_SCHEDULE",
                          "NMR_DETAIL_LOG") if k in os.environ])
    rows = []
    for i, (arm, (threads, mode, location)) in enumerate(schedule, 1):
        # Each call starts from scratch and may only create files inside a new subdirectory.
        with tempfile.TemporaryDirectory(prefix="acn-bench-", dir=work[location].resolve()) as temp:
            emit(record="start", index=i, arm=arm, requested=threads, io=mode, work_index=location)
            row = measure(args, tool, Path(temp), n, body, threads, mode)
            row.update(index=i, arm=arm, requested=threads, io=mode, work_index=location)
            emit(record="run", **row)
            rows.append(row)
            if not row["ok"]:
                print("Stopped after unsuccessful run. Check returncode, version, threads, MPI reports and site runtime.",
                      file=sys.stderr)
                return 1
    emit(record="summary", **summary(rows, args.test, args.cores))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
