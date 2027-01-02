#!/usr/bin/env python3
"""Read-only Auto-ConfoNMR timing inventory and between-project comparison."""
import argparse
import collections
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import sys

V62 = "AutoConfoNMR_V6.2"
V5 = "AutoConfoNMR_V5.0"
DURATION = r"(\d+)\s*d,\s*(\d+)\s*h,\s*(\d+)\s*min,\s*([\d.]+)\s*sec"
ORCA_TIME = (r"TOTAL RUN TIME:\s*(\d+) days?\s+(\d+) hours?\s+(\d+) minutes?"
             r"\s+(\d+) seconds?\s+(\d+) msec")
ORCA_MODULES = {
    "startup calculation": "startup", "scf iterations": "scf_iterations",
    "scf gradient evaluation": "scf_gradient", "scf response": "scf_response",
    "geometry relaxation": "relaxation", "property integrals": "property_integrals",
    "property calculations": "properties",
}
COUNTS = ("crest gfn2_opt omol sph loose loose_unique strict sp freq rescue_opt "
          "rescue_freq rescue_sp thermal nmr").split()
STAGES = ("CREST_B2 GFN2_ALPB OMol_solvation SPH_rank D_LooseOpt A_Opt SMD "
          "endpoint_SPH Freq rescue Shermo NMR_fast").split()
# Prefixes of SHA-256 over LF-normalized files at the reviewed commits.
# Reference matches identify these files only, never the whole project.
REFERENCE_KEYS = ("nmrflow", "workflow_cli", "workflow_execution", "v62_proxy", "v62_dft_funnel")
REFERENCE = {
    "3bad9e2": ("3763479afe836f72fece", None, None, None, None),
    "171334e": ("701301ccdeb1cfde89e5", "cc8f8e20d5736fa7921c", "323530dcb83f86df01e4", None, None),
    "d3b47ad": ("10a7df305fcf44ab0be1", "cc8f8e20d5736fa7921c", "ba6714025dbc2c010d7e",
                "3251ead8930fefc29ccf", "7ae8311f32b49a2bbcc1"),
    "2cb9ec5": ("10a7df305fcf44ab0be1", "76219083436b7f46151b", "ba6714025dbc2c010d7e",
                "3251ead8930fefc29ccf", "7ae8311f32b49a2bbcc1"),
    "fae351f/642a761": ("a63bb51d713aee0b06c8", "76219083436b7f46151b", "ba6714025dbc2c010d7e",
                        "4b29d99df374c13fa4b4", "d47a0bcf96b59ef13c40"),
}


def token(data):
    return hashlib.sha256(data).hexdigest()[:20]


def num(x):
    if type(x) in (int, float) and math.isfinite(x):
        return x


def fields(obj, names):
    if isinstance(obj, dict):
        return {k: num(obj[k]) for k in names if num(obj.get(k)) is not None}
    return {}


def safe_file(root, path):
    try:
        return (not path.is_symlink() and path.resolve().is_relative_to(root)
                and path.is_file())
    except (OSError, RuntimeError):
        return False


def safe_dir(root, path):
    try:
        return path.resolve() == path and path.is_relative_to(root) and path.is_dir()
    except (OSError, RuntimeError):
        return False


def read_obj(root, path):
    if safe_file(root, path):
        try:
            obj = json.loads(path.read_bytes())
            if isinstance(obj, dict):
                return obj
        except (OSError, ValueError):
            pass
    return {}


def _stamp(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _verification(expected, digest):
    if expected is None:
        return "unverified"
    return "verified" if expected == digest.hexdigest() else "conflict"


def _log_sample(path, expected=None):
    """Parse bounded windows and, when a receipt exists, hash the same byte stream."""
    before = _stamp(path)
    size = before[2]
    window = 64 * 1024
    gap = max(0, size - 2 * window)
    with path.open("rb") as f:
        head = f.read(window)
        digest = hashlib.sha256(head) if expected is not None else None
        if digest is None:
            if gap:
                f.seek(gap, 1)
        else:
            remaining = gap
            while remaining:
                data = f.read(min(remaining, 1024 * 1024))
                if not data:
                    break
                digest.update(data)
                remaining -= len(data)
        tail = f.read(window)
        if digest is not None:
            digest.update(tail)
    status = _verification(expected, digest)
    if _stamp(path) != before or len(head) + gap + len(tail) != size:
        status = "unstable"
    # An artificial newline inside contiguous bytes breaks termination markers.
    sample = head + (b"\n" if gap else b"") + tail
    return sample.decode("utf-8", errors="replace"), size, status


def sample_text(path):
    return _log_sample(path)[0]


def seconds(match):
    d, h, m, s, *ms = map(float, match.groups())
    return d * 86400 + h * 3600 + m * 60 + s + (ms[0] / 1000 if ms else 0)


def orca_modules(text):
    """Only read the final ORCA summary table, never free-form timings or SCF estimates."""
    _, found, tail = text.rpartition("Timings for individual modules:")
    if not found:
        return {}
    durations = {}
    for line in tail.splitlines():
        if "ORCA TERMINATED" in line or "TOTAL RUN TIME" in line:
            break
        label, sep, value = line.partition("...")
        name = ORCA_MODULES.get(" ".join(label.lower().split()))
        if name and sep:
            match = re.match(r"\s*(\d{1,12}(?:\.\d+)?)\s+sec\b", value)
            # Duplicate entries cannot unambiguously be assigned to a single module.
            durations[name] = float(match[1]) if match and name not in durations else None
    return {k: v for k, v in durations.items() if v is not None}


def parse_log(text, tool):
    """Select xTB 'total:', never the subsequent SCF timer."""
    row = {}
    if tool == "orca":
        timings = list(re.finditer(ORCA_TIME, text, re.I))
        timing = timings[-1] if timings else None
        row["normal"] = "ORCA TERMINATED NORMALLY" in text
        version = re.search(r"Program Version\s+(\d+\.\d+\.\d+)", text, re.I)
        ranks = re.findall(r"Program running with\s+(\d{1,7})\s+parallel MPI-processes\b", text, re.I)
        if ranks:
            row["mpi_reports"] = sorted(set(map(int, ranks)))
        modules = orca_modules(text)
        if modules:
            row["orca_modules_s"] = modules
    else:
        if tool == "xtb":
            totals = list(re.finditer(r"(?im)^\s*total:[ \t]*\r?$", text))
            part = text[totals[-1].end():].strip().splitlines()[:3] if totals else []
            block = "\n".join(part)
            for kind in ("CPU", "wall"):
                m = re.search(r"estimated\s+" + kind + r"\s+time\s+([0-9]+(?:\.[0-9]+)?)\s+min", text, re.I)
                if m:
                    row["estimated_" + kind.lower() + "_min"] = float(m[1])
            m = re.search(r"(?:numerical|analytical) hessian:\s*\*\s*wall-time:\s*" + DURATION, text, re.I)
            if m:
                row["hessian_wall_s"] = round(seconds(m), 6)
            row["normal"] = bool(re.search(r"\bnormal termination of xtb\b", text, re.I))
            version = re.search(r"xtb version\s+(\d+\.\d+\.\d+)", text, re.I)
        else:
            block = text.rpartition("Wall Time Summary")[2] if "Wall Time Summary" in text else ""
            row["normal"] = bool(re.search(r"\b(?:CREST terminated normally|normal termination of CREST)\b",
                                            text, re.I))
            version = re.search(r"Version\s+(\d+\.\d+\.\d+)", text)
            calls = re.search(r"number of energy\+grad calls:\s*(\d+)", block, re.I)
            if calls:
                row["energy_grad_calls"] = int(calls[1])
        timing = re.search(r"wall-time:\s*" + DURATION, block, re.I)
        cpu = re.search(r"cpu-time:\s*" + DURATION, block, re.I)
        ratio = re.search(r"ratio c/w:\s*([0-9]+(?:\.[0-9]+)?)", block, re.I)
        if cpu:
            row["engine_cpu_s"] = seconds(cpu)
        if ratio:
            row["reported_cpu_wall"] = float(ratio[1])
        reports = re.findall(r"(?:omp threads|CPUs[ \t]*/[ \t]*threads)[ \t]*:[ \t]*(\S*)", text, re.I)
        threads = {int(v) for v in reports if re.fullmatch(r"[0-9]{1,7}", v)}
        if any(not re.fullmatch(r"[0-9]{1,7}", v) for v in reports):
            row["invalid_thread_report"] = True
        if tool == "crest":
            threads.update(map(int, re.findall(r"-T\s+(\d+)\s+\(CPUs/Threads selected\)", text, re.I)))
        if threads:
            row["thread_reports"] = sorted(threads)
    if timing:
        row["engine_wall_s"] = round(seconds(timing), 6)
    if version:
        row["version"] = version[1]
    return row


def stats(values):
    a = sorted(v for v in values if num(v) is not None)
    if not a:
        return {"n": 0}
    return dict(n=len(a), total=round(sum(a), 6), p50=round(statistics.median(a), 6),
                p95=a[math.ceil(len(a) * .95) - 1], maximum=a[-1])


XTB_STEPS = ("opt", "alpb", "gas", "sph")
CREST_STEPS = ("crest_v4", "crest_gff", "crest_gfn2", "gfn2_crest", "gfn2_openconf")
ORCA_STEPS = ("opt1", "opt2", "opt3", "sp", "freq", "rescue_freq", "rescue_sp",
              "nmrNMR_fast", "nmrNMR_acc")


def stage_kind(cwd):
    """Use the same fixed vocabulary for logs, historical events and live samples."""
    parts = str(cwd).replace("\\", "/").rstrip("/").split("/")
    folder = parts[-1]
    if folder == "xtb_version":
        return "xtb_version"
    if folder in CREST_STEPS:
        return folder
    if folder in ORCA_STEPS:
        return "orca_" + folder
    if folder in XTB_STEPS:
        if folder == "sph" and len(parts) >= 3 and parts[-3] == "conformers":
            return "xtb_endpoint_sph"
        return "xtb_" + folder
    return "other"


def event_class(e):
    argv = e.get("argv") or []
    if not isinstance(argv, list) or not argv or not isinstance(argv[0], str):
        return "other"
    kind = stage_kind(e.get("cwd", ""))
    if "--version" in argv and kind != "xtb_version":
        return "version"
    # Legacy CREST and the following clustering pass share a working directory.
    if str(e.get("log", "")).replace("\\", "/").rsplit("/", 1)[-1] == "isostat.log":
        return "isostat"
    return kind


def candidate_index(cwd, indices):
    # Historical absolute paths can refer to a different mount. Never open them.
    parts = str(cwd).replace("\\", "/").rstrip("/").split("/")
    for i in range(len(parts) - 1, 0, -1):
        if parts[i] in ("sampling", "conformers", "shermo", "dft_dedup"):
            return indices.get(parts[i-1])
    return None


def events(root, indices=None):
    path = root / "运行日志/software_events.jsonl"
    if not safe_file(root, path):
        return {"present": False}
    opens = {}
    groups = collections.defaultdict(collections.Counter)
    elapsed = collections.defaultdict(list)
    first_seen = []
    malformed = orphan = duplicates = 0
    with path.open("rb") as f:
        for line in f:
            try:
                e = json.loads(line)
                key = e["cwd"], e["log"]
                t = datetime.strptime(e["time"], "%Y-%m-%d %H:%M:%S")
                if e["event"] == "started":
                    if key in opens:
                        duplicates += 1
                    stage = event_class(e)
                    index = candidate_index(e["cwd"], indices or {})
                    if index is not None and index not in first_seen:
                        first_seen.append(index)
                    buckets = (("all", stage), (index, stage))
                    opens[key] = t, buckets
                    for bucket in buckets:
                        groups[bucket]["started"] += 1
                elif e["event"] == "finished":
                    if key not in opens:
                        orphan += 1
                        continue
                    begin, buckets = opens.pop(key)
                    dt = (t - begin).total_seconds()
                    if e.get("returncode") != 0:
                        for bucket in buckets:
                            groups[bucket]["failed"] += 1
                    elif dt < 0:
                        malformed += 1
                    else:
                        for bucket in buckets:
                            elapsed[bucket].append(dt)
            except (ValueError, KeyError, TypeError, AttributeError):
                malformed += 1
    by_index = collections.defaultdict(dict)
    for (index, stage), counts in groups.items():
        by_index[index][stage] = dict(counts, ok_elapsed_whole_s=stats(elapsed[index, stage]))
    return dict(present=True, malformed=malformed, orphan_finishes=orphan,
                duplicate_starts=duplicates, unfinished=len(opens),
                by_kind=by_index["all"], first_seen_order=first_seen,
                by_candidate={str(k): by_index[k] for k in first_seen}, unassigned=by_index[None])


def workflow(root):
    code = {}
    for name in ("nmrflow", "sampling", "workflow_cli", "workflow_execution",
                 "v62_proxy", "v62_dft_funnel", "science_formats"):
        p = root / "workflow" / (name + ".py")
        if safe_file(root, p):
            code[name] = p.read_bytes().replace(b"\r\n", b"\n")
    cli = code.get("workflow_cli", b"")
    if b"refresh=False" in cli and b"enabled(cfg)" in cli:
        strategy = "deferred_if_v62"
    elif b"refresh_from_env()" in (cli or code.get("nmrflow", b"")):
        strategy = "per_event_likely"
    else:
        strategy = "unknown"
    files = {k: token(v) for k,v in code.items()}
    key = tuple(files.get(k) for k in REFERENCE_KEYS)
    return dict(refresh_hint=strategy, files=files,
                matching_reference=next((rev for rev,v in REFERENCE.items() if v == key), None))


def _verified(row):
    # Older acn-scan-1 JSON files lack these checks. Never infer them from a case ID.
    return (row.get("log_verification") == row.get("input_verification") == "verified"
            and not row.get("log_conflict") and not row.get("input_conflict"))


def collect_call(root, folder, name, tool, stage, cfg):
    path = folder / name
    if not safe_file(root, path):
        return None
    row = dict(kind=stage, normal=False, log_verification="unverified", input_verification="unverified")
    if re.fullmatch(r"c[0-9]{1,9}", folder.parent.name):
        row["conformer"] = int(folder.parent.name[1:])
    source = folder / "receipt.json"
    inp = path.with_suffix(".inp") if tool == "orca" else folder/("input.xyz" if tool == "crest" else "s.xyz")
    try:
        receipt_stamp = _stamp(source) if safe_file(root, source) else None
        receipt = read_obj(root, source) if receipt_stamp else {}
        expected_input = receipt.get("input_sha256")
        if tool == "orca":
            expected_log = receipt.get("output_sha256")
            expected_input = receipt.get("actual_input_sha256", expected_input)
        else:
            outputs = receipt.get("outputs")
            expected_log = outputs.get(name) if isinstance(outputs, dict) else None
        text, size, status = _log_sample(path, expected_log)
        row.update(log_bytes=size, log_verification=status, **parse_log(text, tool))
        if safe_file(root, inp):
            before = _stamp(inp)
            deck = inp.read_bytes()
            row["input_verification"] = (_verification(expected_input, hashlib.sha256(deck))
                                         if _stamp(inp) == before else "unstable")
            if tool == "orca":
                for k in ("nprocs", "maxcore"):
                    m = re.search(rb"\b" + k.encode() + rb"\s+(\d+)", deck, re.I)
                    if m:
                        row[k] = int(m[1])
                row["defgrid3"] = b"DEFGRID3" in deck.upper()
                row["cpcm"] = b"CPCM" in deck.upper()
        if receipt_stamp and _stamp(source) != receipt_stamp:
            row.update(log_verification="unstable", input_verification="unstable")
    except OSError:
        # A stage can be replaced while collecting. Keep the inventory entry only.
        row.update(log_verification="unstable", input_verification="unstable")
    if row["log_verification"] == "conflict":
        row["log_conflict"] = True
    if row["input_verification"] == "conflict":
        row["input_conflict"] = True
    if _verified(row):
        if tool in ("xtb", "crest") and num(receipt.get("wall_s")) is not None:
            row["receipt_wall_s"] = receipt["wall_s"]
        args = receipt.get("argv")
        if tool == "orca":
            row["case"] = token(deck)
        elif (tool == "xtb" and isinstance(args, list) and len(args) > 1
              and all(isinstance(a, str) for a in args)):
            row["case"] = token(deck + b"\x00" + json.dumps(args[1:]).encode())
    threads = row.get("thread_reports")
    if threads or "nprocs" in row:
        row["thread_mismatch"] = bool(row.get("invalid_thread_report") or
                                      (threads or [row["nprocs"]]) != [cfg.get("cores")])
    if row.get("mpi_reports") and row["mpi_reports"] != [cfg.get("cores")]:
        row["thread_mismatch"] = True
    return row


def audit_summary(doc):
    counts = fields(doc.get("counts"), COUNTS)
    result = dict(counts=counts, stages={})
    required = ("gfn2_opt", "omol", "sph", "sp")
    if all(k in counts for k in required):
        result["expected_xtb_fresh"] = (counts["gfn2_opt"] + 2*counts["omol"] +
                                        counts["sph"] + counts["sp"])
    for key in STAGES:
        if key in doc.get("stages", {}):
            result["stages"][key] = fields(doc["stages"][key], ["wall_s", "allocated_core_h"])
    return result


def collect_candidate(root, run, cfg):
    rows = []
    def take(folder, name, tool):
        row = collect_call(root, folder, name, tool, stage_kind(folder), cfg)
        if row:
            rows.append(row)

    sampling = run / "sampling"
    if safe_dir(root, sampling):
        for folder in sorted(sampling.iterdir()):
            if not safe_dir(root, folder):
                continue
            if re.fullmatch("c[0-9]+", folder.name):
                for step in XTB_STEPS:
                    take(folder/step, "run.log", "xtb")
            elif folder.name in CREST_STEPS:
                take(folder, "run.log" if folder.name == "crest_v4" else "crest.log", "crest")
    confs = run / "conformers"
    if safe_dir(root, confs):
        for folder in sorted(confs.glob("c[0-9]*")):
            if not safe_dir(root, folder):
                continue
            take(folder/"sph", "run.log", "xtb")
            for step in ORCA_STEPS:
                if safe_dir(root, folder/step):
                    for path in sorted((folder/step).glob("*.log")):
                        if path.stem.lower().startswith("orca_") or path.stem in ("nmr", "job"):
                            take(path.parent, path.name, "orca")
    return rows


def summarize(rows):
    groups = {}
    for kind in sorted({r["kind"] for r in rows}):
        subset = [r for r in rows if r["kind"] == kind]
        valid = [r for r in subset if r["normal"]]
        groups[kind] = dict(logs=len(subset), normal=len(valid),
                            mismatches=sum(bool(r.get("thread_mismatch")) for r in subset),
                            unknown_threads=sum("thread_mismatch" not in r for r in subset),
                            input_conflicts=sum(bool(r.get("input_conflict")) for r in subset),
                            log_verified=sum(r.get("log_verification") == "verified" for r in subset),
                            log_conflicts=sum(r.get("log_verification") == "conflict" for r in subset),
                            log_unstable=sum(r.get("log_verification") == "unstable" for r in subset),
                            log_unverified=sum(r.get("log_verification", "unverified") == "unverified"
                                               for r in subset),
                            engine_s=stats(r.get("engine_wall_s") for r in valid),
                            receipt_s=stats(r.get("receipt_wall_s") for r in valid if _verified(r)),
                            cpu_wall_median=stats(r.get("reported_cpu_wall") for r in valid).get("p50"))
    return groups


def scan(root):
    root = Path(root).resolve()
    cfg = read_obj(root, root / "job.json") or read_obj(root, root / "job_compute.json")
    if not cfg or not cfg.get("output") or not cfg.get("candidates"):
        raise ValueError("Missing project configuration, output or candidates")
    output = root / cfg["output"]
    if not safe_dir(root, output):
        raise ValueError("Expected an in-project output directory, without symlinks")
    meta = fields(cfg, ("cores","memory_gb","orca_maxcore_mb","max_conformers","sp_freq_window_kcal"))
    meta["protocol"] = cfg.get("protocol") if cfg.get("protocol") in (V62, V5) else "unknown"
    meta["polyol"] = cfg.get("hbond_profile") == "polyol"
    meta.update(fields(cfg.get("v62"), ("N_dft", "N_sph")))
    candidates, rows = [], []
    for index, candidate in enumerate(cfg["candidates"], 1):
        cid = candidate["id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", cid):
            raise ValueError("Invalid candidate ID")
        run = output / cid
        item = dict(index=index, available=safe_dir(root, run))
        inp = root / candidate["input"]
        if safe_file(root, inp):
            item["source"] = token(inp.read_bytes())
        candidates.append(item)
        if item["available"]:
            sampling = read_obj(root, run/"sampling/sampling.json")
            item["workload"] = fields(sampling, ("gff_raw_count", "gff_filtered_count", "gff_sent_to_gfn2",
                                                  "gfn2_final_count", "input_frame_count"))
            if isinstance(sampling.get("fallback_used"), bool):
                item["workload"]["fallback_used"] = sampling["fallback_used"]
            manifest = read_obj(root, run/"conformers.json")
            item["workload"].update(fields(manifest, ("ensemble_total", "dft_selected")))
            doc = read_obj(root, run/"v62_audit.json")
            if doc:
                item["audit"] = audit_summary(doc)
            state = read_obj(root, run/"state.json").get("status")
            item["complete_flag"] = state == "complete"
            calls = collect_candidate(root, run, cfg)
            item["inventory"] = summarize(calls)
            rows.extend(dict(row, candidate=index) for row in calls)
    indices = {c["id"]: i for i, c in enumerate(cfg["candidates"], 1)}
    return dict(schema="acn-scan-1", config=meta, workflow=workflow(root), candidates=candidates,
                events_all_history=events(root, indices), inventory=summarize(rows), calls=rows)


def ratio(a, b):
    return round(a/b, 4) if a is not None and b else None


def compare(a, b):
    if any(x.get("schema") != "acn-scan-1" for x in (a, b)):
        raise ValueError("Need two scan JSON files")
    def paired(x, kind):
        cases = collections.defaultdict(list)
        for r in x["calls"]:
            if (r["kind"] == kind and _verified(r) and r.get("case") and r.get("normal") and
                    r.get("engine_wall_s", 0) > 0 and r.get("version") and r.get("thread_mismatch") is False):
                cases[(r["case"], r["version"])].append(r)
        return cases
    def matched_ratios(p, q, module=None):
        def durations(rows):
            if module is None:
                return [r["engine_wall_s"] for r in rows]
            return [v for r in rows if (v := num(r.get("orca_modules_s", {}).get(module))) is not None and v > 0]
        ratios = []
        for key in p.keys() & q.keys():
            old, new = durations(p[key]), durations(q[key])
            if old and new:
                ratios.append(ratio(statistics.median(new), statistics.median(old)))
        return ratios
    def sources(x):
        keys = [c.get("source") for c in x["candidates"]]
        return sorted(keys) if keys and all(keys) else None

    same = a["config"].get("cores") == b["config"].get("cores") and bool(a["config"].get("cores"))
    groups = {}
    for kind in sorted(set(a["inventory"]) | set(b["inventory"])):
        old, new = [x["inventory"].get(kind, {}).get("engine_s", {"n":0}) for x in (a,b)]
        p, q = paired(a, kind), paired(b, kind)
        pairs = matched_ratios(p, q) if same else []
        groups[kind] = dict(normal_timed_counts=[old["n"], new["n"]],
                            cumulative_ratio=ratio(new.get("total"), old.get("total")),
                            median_ratio=ratio(new.get("p50"), old.get("p50")),
                            matched_cases=len(pairs),
                            median_matched_ratio=statistics.median(pairs) if pairs else None,
                            max_matched_ratio=max(pairs, default=None))
        if pairs and kind.startswith("orca_"):
            groups[kind]["orca_modules"] = {
                module: dict(matched_cases=len(values), median_matched_ratio=statistics.median(values))
                for module in ORCA_MODULES.values() if (values := matched_ratios(p, q, module))
            }
    return dict(schema="acn-comparison-1", ratio_direction="second/first", same_core_count=same,
                same_sources=(sources(a) == sources(b) if sources(a) and sources(b) else None),
                configs=[a["config"], b["config"]], groups=groups)


def collect(slow, normal, out):
    """Prepare a private return directory without writing into either project."""
    roots = {"slow": slow.resolve(strict=True)}
    if normal is not None:
        roots["normal"] = normal.resolve(strict=True)
        if roots["slow"].samefile(roots["normal"]):
            raise ValueError("Use distinct projects or omit --normal")
    if out.is_symlink() or out.exists():
        raise FileExistsError("Choose a new --out directory")
    target = out.resolve()
    if any(target.is_relative_to(root) for root in roots.values()):
        raise ValueError("Keep --out outside both projects")
    reports = {label: scan(root) for label, root in roots.items()}
    if "normal" in reports:
        reports["compare"] = compare(reports["normal"], reports["slow"])
    # Pre-serialize before creating any files. An existing directory is never reused.
    payloads = {label + ".json": json.dumps(report, allow_nan=False, indent=2) + "\n"
                for label, report in reports.items()}
    target.mkdir(mode=0o700)
    for name, payload in payloads.items():
        with (target/name).open("x", encoding="utf-8", newline="\n") as f:
            f.write(payload)
    return dict(schema="acn-collect-1", files=list(payloads),
                review_for_return=[k + ".json" for k in roots],
                no_stage_logs=[k for k in roots if not reports[k]["calls"]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(required=True, dest="action")
    run = actions.add_parser("collect", help="Scan the slow project and optionally a normal reference")
    run.add_argument("--slow", required=True, type=Path)
    run.add_argument("--normal", type=Path)
    run.add_argument("--out", type=Path, default=Path("acn-report"), help="New directory outside projects")
    actions.add_parser("scan").add_argument("project", type=Path)
    pair = actions.add_parser("compare")
    pair.add_argument("baseline", type=Path)
    pair.add_argument("trial", type=Path)
    args = parser.parse_args()
    if args.action == "collect":
        try:
            report = collect(args.slow, args.normal, args.out)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, OverflowError) as exc:
            parser.exit(1, "Collection failed: " + str(exc) + "\n")
    elif args.action == "scan":
        report = scan(args.project)
    else:
        report = compare(json.loads(args.baseline.read_bytes()), json.loads(args.trial.read_bytes()))
    json.dump(report, sys.stdout, allow_nan=False, indent=2)
    print()


if __name__ == "__main__":
    main()
