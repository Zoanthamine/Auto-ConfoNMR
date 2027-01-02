#!/usr/bin/env python3
"""Bracket same-run boundary events with completed live samples, offline only."""
import argparse
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile


# The site's existing operation names do not specify a before/after edge.
OPERATIONS = {"torch_import", "torch_threads", "torch_load", "omol_predict", "omol_release", "external_opt"}
EVENTS = OPERATIONS | {f"{name}_{edge}" for edge in ("before", "after")
          for name in ("candidate", "torch_import", "set_threads", "load_weights",
                       "first_predict", "validation", "release_model", "command")}
SMALL = 65536
MARGIN = .001  # live timestamps are rounded to milliseconds


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key")
    return result


def _parse(data, limit):
    if len(data) > limit:
        raise ValueError("Oversized input")
    result = json.loads(data.decode("utf-8"), object_pairs_hook=_object)
    if not isinstance(result, dict):
        raise ValueError("Expected object")
    return result


def _open(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Expected regular file")
    return path.open("rb")


def _config(path):
    with _open(path) as stream:
        return _parse(stream.read(SMALL + 1), SMALL)


def _seconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value < 253402300800:
        raise ValueError("Invalid seconds")
    return value


def _samples(folder):
    info = _config(folder / "field.json")
    if (info["schema"] != "acn-field-result-1" or info["mode"] != "live"
            or info["review_for_return"] != ["field.json", "live.jsonl"]
            or type(info["records"]) is not int or info["records"] < 1):
        raise ValueError("Expected complete live capture")
    digest = hashlib.sha256()
    last_start = last_end = None
    index = 0
    limit = 8 * 1024 * 1024
    with _open(folder / "live.jsonl") as data:
        for index, line in enumerate(iter(lambda: data.readline(limit + 1), b""), 1):
            digest.update(line)
            row = _parse(line, limit)
            end = _seconds(row["time_unix_s"])
            start = end - _seconds(row["scan_s"])
            if type(row["sample"]) is not int or row["sample"] != index or not row["processes"]:
                raise ValueError("Incomplete sample")
            if last_end is not None:
                # Check the wall clock against the monotonic start-to-start interval.
                interval = _seconds(row["interval_s"])
                if (end <= last_end or start < last_end - MARGIN or not interval
                        or abs(start - last_start - interval) > .01):
                    raise ValueError("Discontinuous clock")
            edges = []
            for item in row.get("handoff", {}).get("events", []):
                stamp = _seconds(item["time_unix_s"])
                if (stamp > end + MARGIN or (last_end is not None and stamp < last_end - MARGIN)
                        or (edges and stamp < edges[-1]) or len(edges) >= 8):
                    raise ValueError("Ambiguous handoff times")
                edges.append(stamp)
            last_start, last_end = start, end
            yield index, start, end, edges
    if digest.hexdigest() != info["data_sha256"] or index != info["records"]:
        raise ValueError("Capture mismatch")


def _events(args):
    aliases = _config(args.event_map) if args.event_map else {}
    if args.event_key == args.time_key or any(
            not k or v not in EVENTS or (k in EVENTS and k != v) for k, v in aliases.items()):
        raise ValueError("Invalid mapping")
    last = previous = None
    group = 0
    with _open(args.events) as stream:
        for index, line in enumerate(iter(lambda: stream.readline(SMALL + 1), b""), 1):
            row = _parse(line, SMALL)
            stamp, name = _seconds(row[args.time_key]), row[args.event_key]
            name = aliases.get(name, name)
            if name not in EVENTS or (last is not None and stamp < last):
                raise ValueError("Invalid event or event order")
            last = stamp
            if args.relative:
                # Never infer the origin from sample 1 or a rounded calendar second.
                stamp = (None if args.origin_unix_ms is None else
                         _seconds((args.origin_unix_ms + stamp) / 1000))
            candidate = row.get("candidate")
            if candidate is not None and type(candidate) not in (str, int):
                raise ValueError("Invalid candidate")
            if candidate is not None and candidate != previous:
                group += 1
            previous = candidate
            yield index, stamp, name, group if candidate is not None else None
    if last is None:
        raise ValueError("Empty event input")


def align(args):
    if args.out.resolve().is_relative_to(args.live.resolve()):
        raise ValueError("Keep the live directory unchanged")
    counts = dict(schema="acn-boundary-alignment-1", events=0, between=0, overlap=0, outside=0, order_only=0)
    # Stage only filtered labels and indices. Consume both inputs fully and check
    # the digest before creating the requested file, even if events end early.
    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as temp, closing(_events(args)) as events:
        def emit(event, status, left=None, right=None, edges=()):
            # Subdivide a full-frame interval only with handoff observations
            # from its right-hand sample. Indices are 1-based, never raw labels.
            before = after = None
            for j, stamp in enumerate(edges, 1):
                if abs(event[1] - stamp) <= MARGIN:
                    status, left, right, before = "overlap", None, None, None
                    break
                if stamp > event[1]:
                    after = j
                    break
                before = j
            counts[status] += 1
            counts["events"] += 1
            result = dict(index=event[0], event=event[2], status=status, left_sample=left, right_sample=right)
            if event[3] is not None:
                result["candidate_group"] = event[3]
            if status == "between" and edges:
                result.update(left_handoff=before, right_handoff=after)
            temp.write((json.dumps(result) + "\n").encode("ascii"))

        current = next(events)
        for i, start, end, edges in _samples(args.live):
            while current and current[1] is not None and current[1] <= end + MARGIN:
                if current[1] >= start - MARGIN:
                    emit(current, "overlap")
                elif i == 1:
                    emit(current, "outside")
                else:
                    emit(current, "between", i - 1, i, edges)
                current = next(events, None)
        while current:
            emit(current, "order_only" if current[1] is None else "outside")
            current = next(events, None)
        temp.seek(0)
        with open(args.out, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
            shutil.copyfileobj(temp, out)
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", type=Path, required=True, help="Completed field.py live directory")
    parser.add_argument("--events", type=Path, required=True, help="Chronological same-run boundary JSONL")
    parser.add_argument("--out", type=Path, required=True, help="New local JSONL outside the live directory")
    parser.add_argument("--relative", action="store_true", help="Use t_rel_ms and operation")
    parser.add_argument("--origin-unix-ms", type=int, help="Known Unix milliseconds of the relative origin")
    parser.add_argument("--time-key")
    parser.add_argument("--event-key")
    parser.add_argument("--event-map", type=Path, help="JSON object mapping local labels to fixed event names")
    args = parser.parse_args(argv)
    if args.origin_unix_ms is not None and (not args.relative or args.origin_unix_ms < 0):
        parser.error("--origin-unix-ms requires --relative and a nonnegative Unix millisecond origin")
    args.time_key = args.time_key or ("t_rel_ms" if args.relative else "time_unix_s")
    args.event_key = args.event_key or ("operation" if args.relative else "event")
    try:
        result = align(args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RuntimeError):
        print("Alignment failed. Check live digest, timestamps, event mapping and fresh output.", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
