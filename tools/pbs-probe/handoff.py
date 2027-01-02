"""Bounded observations between full scans. No tracing or hooks in the workflow."""
import os
import re
import time

import observe
from driver_log import DriverLog


MAP_LIMIT = 1024 * 1024
TORCH = re.compile(rb"/libtorch_(?:cpu|python)\.so(?:\.[0-9.]+)?(?: \(deleted\))?\n")


def _mapping(directory):
    """Stop at a positive match. Neither addresses nor paths leave this call."""
    try:
        with os.fdopen(os.open("maps", os.O_RDONLY, dir_fd=directory), "rb", buffering=0) as f:
            remaining, tail = MAP_LIMIT, b""
            while remaining:
                block = f.read(min(remaining, 65536))
                if not block:
                    return "not_seen"
                if TORCH.search(tail + block):
                    return "seen"
                tail = block[-96:] if len(block) >= 96 else (tail + block)[-96:]
                remaining -= len(block)
            return "limited"
    except OSError:
        return "unavailable"


def _reaped(raw):
    # Fields 16 and 17 include children accounted for at wait(), not live CPU usage.
    fields = raw.rpartition(b") ")[2].split()
    return int(fields[13]) + int(fields[14])


class Handoff:
    """Only the validated root's main thread and one newly seen direct child."""
    def __init__(self, pid, identity, seen, candidates):
        self.pid, self.identity = pid, identity
        self.seen, self.candidates = seen, candidates
        self.log = DriverLog()
        self.children = self.mask = self.last = self.reaped = None
        self.child = None
        self.checks, self.events = 0, []
        self.reaped_delta = None
        self.mapping_checks = 0
        self.last_search = None
        self.post_model = self.opt_seen = self.stop_search = False

    def _child(self, pid, parent_mask):
        with observe._process(pid) as (read, _):
            m = observe._member(read, pid, self.pid, self.identity, self.seen)
            if m is None:
                return None
            kind, _, _, _, _, seq, status, _, _, cwd = m
            stage, candidate = observe._stage(cwd, self.candidates) if cwd else ("other", None)
            mask = observe._affinity(status)
            same = mask == parent_mask if mask and parent_mask else None
            return dict(kind=kind, stage=stage, first_seen_candidate=candidate,
                        process_seq=seq, affinity_cpus=len(mask) or None,
                        previous_parent_same=(mask == self.mask if mask and self.mask else None),
                        parent_main_affinity_same=same)

    def _check_mapping(self, read, now, stage, idle):
        if self.stop_search:
            return None
        self.opt_seen |= stage == "xtb_opt"
        post = stage in ("xtb_alpb", "xtb_gas", "xtb_sph") or stage.startswith("orca_")
        # A baseline, bounded checks in the opt -> single point gap and a post-model check.
        # Even a long series of optimizations cannot cause continuous mapping reads.
        search = (self.last_search is None or (post and not self.post_model)
                  or (idle and self.opt_seen and self.mapping_checks < 10 and now - self.last_search >= 1))
        if not search:
            return None
        self.mapping_checks += 1
        self.last_search, self.post_model = now, self.post_model or post
        state = _mapping(read.directory)
        self.stop_search = state in ("seen", "unavailable") or self.mapping_checks >= 11
        return state

    def _record(self, read, member, children):
        now = time.monotonic()
        mask = observe._affinity(member[6])
        ids = None if children is None else tuple(sorted(c for c in children if c != os.getpid()))
        changed = ids != self.children or mask != self.mask
        new = None
        # A fork may be visible before exec. Retry a still unclassified child.
        if ids and len(ids) == 1 and (ids != self.children or not self.child
                                      or self.child["kind"] not in ("xtb", "orca", "crest")):
            try:
                new = self._child(ids[0], mask)
            except (FileNotFoundError, ProcessLookupError):
                pass
            changed |= self.child != new
            self.child = new
        elif not ids or len(ids) != 1:
            self.child = None
        stage = self.child["stage"] if self.child else "other"
        mapping = self._check_mapping(read, now, stage, ids == ())
        if changed or mapping or self.last is None:
            event = dict(time_unix_s=round(time.time(), 3), parent_cpus=len(mask) or None,
                         previous_parent_cpus=len(self.mask) if self.mask else None,
                         previous_check_s=round(now-self.last, 6) if self.last is not None else None,
                         parent_mask_changed=(mask != self.mask if mask and self.mask else None),
                         direct_children=len(ids) if ids is not None else None)
            if new:
                event["child"] = new
            if mapping:
                event["torch_mapping"] = mapping
            self.events.append(event)
        self.children, self.mask, self.last = ids, mask, now

    def full(self, read, member, children, raw, hz):
        total = _reaped(raw)
        self.reaped_delta = (round((total - self.reaped) / hz, 6)
                             if self.reaped is not None and total >= self.reaped else None)
        self.reaped = total
        self._record(read, member, children)

    def between(self, start, interval):
        # Never increase the rate of full tree, thread, log or node scans.
        step = max(.25, interval / 8)
        for i in range(1, 8):
            due = start + i * step
            if due >= start + interval:
                break
            delay = due - time.monotonic()
            if delay <= 0:
                continue
            time.sleep(delay)
            if time.monotonic() >= start + interval:
                break
            observe._require(observe._job() == self.identity)
            try:
                with observe._process(self.pid) as (read, _):
                    root = observe._member(read, self.pid, None, self.identity, self.seen)
                    if root is None or root[0] != "python":
                        break
                    children = read(f"task/{self.pid}/children")
                    self._record(read, root, [int(c) for c in children.split()])
                    self.checks += 1
            except (FileNotFoundError, ProcessLookupError):
                break

    def flush(self):
        data = dict(events=self.events, extra_checks=self.checks, reaped_children_cpu_s=self.reaped_delta)
        self.events, self.checks, self.reaped_delta = [], 0, None
        return data
