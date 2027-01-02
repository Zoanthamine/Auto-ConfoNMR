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


def sample_text(path):
    # The executable header and final timing block suffice even for huge logs.
    with path.open("rb") as f:
        head = f.read(65536)
        if len(head) == 65536:
            f.seek(max(65536, f.seek(0, 2) - 65536))
            head += b"\n" + f.read(65536)
    return head.decode("utf-8", errors="replace")


def seconds(match):
    d, h, m, s, *ms = map(float, match.groups())
    return d * 86400 + h * 3600 + m * 60 + s + (ms[0] / 1000 if ms else 0)


def parse_log(text, tool):
    """Select xTB 'total:', never the subsequent SCF timer."""
    row = {}
    if tool == "orca":
        timing = re.search(ORCA_TIME, text, re.I)
        row["normal"] = "ORCA TERMINATED NORMALLY" in text
        version = re.search(r"Program Version\s+(\d+\.\d+\.\d+)", text, re.I)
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


def event_class(e):
    argv = e.get("argv") or []
    if not isinstance(argv, list) or not argv or not isinstance(argv[0], str):
        return "other"
    folder = Path(str(e.get("cwd", ""))).name
    exe = Path(argv[0]).name.lower()
    if "--version" in argv:
        return "version"
    if "s.xyz" in argv and "--gfn" in argv:
        return "xtb_" + (folder if folder in ("opt","sph","alpb","gas") else "other")
    if folder in ("freq", "rescue_freq", "opt1", "opt2", "opt3", "sp", "rescue_sp"):
        return "orca_" + folder
    if "crest" in exe or folder in ("crest_v4", "crest_gff", "crest_gfn2", "gfn2_crest"):
        return "crest"
    return "other"


def events(root):
    path = root / "运行日志/software_events.jsonl"
    if not safe_file(root, path):
        return {"present": False}
    opens = {}
    groups = collections.defaultdict(collections.Counter)
    elapsed = collections.defaultdict(list)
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
                    opens[key] = t, stage
                    groups[stage]["started"] += 1
                elif e["event"] == "finished":
                    if key not in opens:
                        orphan += 1
                        continue
                    begin, stage = opens.pop(key)
                    dt = (t - begin).total_seconds()
                    if e.get("returncode") != 0:
                        groups[stage]["failed"] += 1
                    elif dt < 0:
                        malformed += 1
                    else:
                        elapsed[stage].append(dt)
            except (ValueError, KeyError, TypeError, AttributeError):
                malformed += 1
    return dict(present=True, malformed=malformed, orphan_finishes=orphan,
                duplicate_starts=duplicates, unfinished=len(opens),
                by_kind={k: dict(v, ok_elapsed_whole_s=stats(elapsed[k])) for k,v in groups.items()})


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


def collect_call(root, folder, name, tool, stage, cfg):
    path = folder / name
    if not safe_file(root, path):
        return None
    row = dict(kind=stage, log_bytes=path.stat().st_size, **parse_log(sample_text(path), tool))
    if re.fullmatch(r"c[0-9]{1,9}", folder.parent.name):
        row["conformer"] = int(folder.parent.name[1:])
    receipt = read_obj(root, folder / "receipt.json")
    if tool in ("xtb", "crest") and num(receipt.get("wall_s")) is not None:
        row["receipt_wall_s"] = receipt["wall_s"]
    if tool == "orca":
        inp = path.with_suffix(".inp")
        if safe_file(root, inp):
            deck = inp.read_bytes()
            expected = receipt.get("actual_input_sha256") or receipt.get("input_sha256")
            if expected and hashlib.sha256(deck).hexdigest() != expected:
                row["input_conflict"] = True
            else:
                row["case"] = token(deck)
            for k in ("nprocs", "maxcore"):
                m = re.search(rb"\b" + k.encode() + rb"\s+(\d+)", deck, re.I)
                if m:
                    row[k] = int(m[1])
            row["defgrid3"] = b"DEFGRID3" in deck.upper()
            row["cpcm"] = b"CPCM" in deck.upper()
    elif tool == "xtb":
        inp = folder / "s.xyz"
        args = receipt.get("argv")
        if safe_file(root, inp) and isinstance(args, list) and args:
            geometry = inp.read_bytes()
            if receipt.get("input_sha256") and hashlib.sha256(geometry).hexdigest() != receipt["input_sha256"]:
                row["input_conflict"] = True
            else:
                row["case"] = token(geometry + b"\x00" + json.dumps(args[1:]).encode())
    threads = row.get("thread_reports")
    if threads or "nprocs" in row:
        row["thread_mismatch"] = bool(row.get("invalid_thread_report") or
                                      (threads or [row["nprocs"]]) != [cfg.get("cores")])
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
    def take(folder, name, tool, stage):
        row = collect_call(root, folder, name, tool, stage, cfg)
        if row:
            rows.append(row)

    sampling = run / "sampling"
    if safe_dir(root, sampling):
        for folder in sorted(sampling.iterdir()):
            if not safe_dir(root, folder):
                continue
            if re.fullmatch("c[0-9]+", folder.name):
                for step in ("opt", "alpb", "gas", "sph"):
                    take(folder/step, "run.log", "xtb", "xtb_" + step)
            elif folder.name == "crest_v4":
                take(folder, "run.log", "crest", "crest_v4")
            elif folder.name in ("crest_gff", "crest_gfn2", "gfn2_crest", "gfn2_openconf"):
                take(folder, "crest.log", "crest", folder.name)
    confs = run / "conformers"
    if safe_dir(root, confs):
        for folder in sorted(confs.glob("c[0-9]*")):
            if not safe_dir(root, folder):
                continue
            take(folder/"sph", "run.log", "xtb", "xtb_endpoint_sph")
            for step in ("opt1","opt2","opt3","sp","freq","rescue_freq","rescue_sp",
                         "nmrNMR_fast","nmrNMR_acc"):
                if safe_dir(root, folder/step):
                    for path in sorted((folder/step).glob("*.log")):
                        if path.stem.lower().startswith("orca_") or path.stem in ("nmr", "job"):
                            take(path.parent, path.name, "orca", "orca_" + step)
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
                            engine_s=stats(r.get("engine_wall_s") for r in valid),
                            receipt_s=stats(r.get("receipt_wall_s") for r in valid),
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
            rows.extend(dict(row, candidate=index) for row in collect_candidate(root, run, cfg))
    return dict(schema="acn-scan-1", config=meta, workflow=workflow(root), candidates=candidates,
                events_all_history=events(root), inventory=summarize(rows), calls=rows)


def ratio(a, b):
    return round(a/b, 4) if a is not None and b else None


def compare(a, b):
    if any(x.get("schema") != "acn-scan-1" for x in (a, b)):
        raise ValueError("Need two scan JSON files")
    def paired(x, kind):
        cases = collections.defaultdict(list)
        for r in x["calls"]:
            if (r["kind"] == kind and r.get("case") and r.get("normal") and
                    r.get("engine_wall_s", 0) > 0 and r.get("version") and r.get("thread_mismatch") is False):
                cases[(r["case"], r["version"])].append(r["engine_wall_s"])
        return cases
    def sources(x):
        keys = [c.get("source") for c in x["candidates"]]
        return sorted(keys) if keys and all(keys) else None

    same = a["config"].get("cores") == b["config"].get("cores") and bool(a["config"].get("cores"))
    groups = {}
    for kind in sorted(set(a["inventory"]) | set(b["inventory"])):
        old, new = [x["inventory"].get(kind, {}).get("engine_s", {"n":0}) for x in (a,b)]
        p, q = paired(a, kind), paired(b, kind)
        pairs = [ratio(statistics.median(q[k]), statistics.median(p[k]))
                 for k in p.keys() & q.keys()] if same else []
        groups[kind] = dict(normal_timed_counts=[old["n"], new["n"]],
                            cumulative_ratio=ratio(new.get("total"), old.get("total")),
                            median_ratio=ratio(new.get("p50"), old.get("p50")),
                            matched_cases=len(pairs),
                            median_matched_ratio=statistics.median(pairs) if pairs else None,
                            max_matched_ratio=max(pairs, default=None))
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
