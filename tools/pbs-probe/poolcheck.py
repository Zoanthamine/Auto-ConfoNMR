#!/usr/bin/env python3
"""Optional two-pass CPU runtime control. No project import, model weights or PBS submission."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import bench
import nodeinfo


def snapshot(phase, torch=None):
    result = dict(phase=phase)
    if hasattr(os, "sched_getaffinity") and Path("/proc/self/task").is_dir():
        main = os.sched_getaffinity(0)
        masks = []
        for task in Path("/proc/self/task").iterdir():
            try:
                masks.append(os.sched_getaffinity(int(task.name)))
            except ProcessLookupError:
                pass
        # An isolated exec checks the inherited mask before loading scientific libraries.
        child = subprocess.check_output([sys.executable, "-I", "-B", "-S", "-c",
            "import os,json; print(json.dumps(sorted(os.sched_getaffinity(0))))"], timeout=15)
        inherited = set(json.loads(child))
        result.update(main_cpus=len(main), threads=len(masks),
                      union_cpus=len(set().union(*masks)), exec_cpus=len(inherited),
                      exec_matches_main=inherited == main)
    if torch is not None:
        result.update(intra=torch.get_num_threads(), inter=torch.get_num_interop_threads())
    return result


def control(cores):
    # Measure the mask immediately after imports, without invoking Torch getters early.
    yield snapshot("entry")
    import numpy as np
    a = np.eye(512)
    a = a @ a
    yield snapshot("numpy")
    import torch
    yield snapshot("torch_import")
    for i in (1, 2):
        torch.set_num_threads(cores)
        yield snapshot(f"pass{i}_set_threads", torch)
        with torch.no_grad():
            layer = torch.nn.Linear(512, 512).double().cpu().eval()
            layer(torch.from_numpy(a)).sum().item()
        yield snapshot(f"pass{i}_forward", torch)
        del layer
        yield snapshot(f"pass{i}_released", torch)
        if i == 1:
            yield snapshot("pass2_entry", torch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cores", type=int, required=True)
    parser.add_argument("--local", action="store_true", help="Local workstation control only")
    args = parser.parse_args()
    if args.cores < 2:
        parser.error("Use at least two allocated CPUs")
    if not args.local and not sys.platform.startswith("linux"):
        parser.error("PBS control requires Linux")
    info = nodeinfo.snapshot()
    if args.local and not hasattr(os, "sched_getaffinity"):
        info["affinity_cpus"] = os.cpu_count()
    warnings = bench.limits(info, args.cores, args.local)
    if os.environ.get("OMP_NUM_THREADS") != str(args.cores):
        parser.error("Start with OMP_NUM_THREADS equal to --cores, as in run_nmr.pbs")
    print(json.dumps(dict(record="header", schema="acn-pool-1", local=args.local,
                          cores=args.cores, quota_cores=info["quota_cores"],
                          cpuset_cpus=info["cpuset_cpus"], warnings=warnings)), flush=True)
    for row in control(args.cores):
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
