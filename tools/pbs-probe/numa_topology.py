"""CPU/memory eligibility only. Keep masks and topology in observer memory."""
from collections import namedtuple
import re
from types import MappingProxyType


# Limit malformed input before expanding ranges or walking any node directories.
_LIMIT = 65536
_RANGE = re.compile(rb"([0-9]{1,5})(?:-([0-9]{1,5}))?")
_HEX = re.compile(rb"[0-9a-fA-F]{1,8}(?:,[0-9a-fA-F]{8})*")
_FIELDS = re.compile(rb"^((?:Cpus|Mems)_allowed(?:_list)?):([^\n]*)", re.M)
_Snapshot = namedtuple("_Snapshot", "cpu_nodes memory_nodes online")


def cpulist(raw):
    """Parse an ordered Linux CPU or node list. Never accept a partial list."""
    if not raw or len(raw) > _LIMIT:
        return set()
    out = set()
    previous = -1
    for item in raw.strip().split(b","):
        match = _RANGE.fullmatch(item)
        if not match:
            return set()
        first, last = int(match[1]), int(match[2] or match[1])
        if not previous < first <= last < _LIMIT:
            return set()
        out.update(range(first, last + 1))
        previous = last
    return out


def _read(relative):
    with open("/sys/devices/system/" + relative, "rb") as stream:
        return stream.read(_LIMIT + 1)


def _online():
    return tuple(_read(path) for path in ("cpu/online", "node/online", "node/has_memory"))


class Topology:
    """One snapshot per full scan, never one sysfs lookup per task or CPU."""

    def snapshot(self):
        try:
            initial = _online()
            cpus, nodes, memory = map(cpulist, initial)
            if not cpus or not nodes or len(nodes) > 256 or not memory or not memory <= nodes:
                return None
            mapping = {}
            for node in nodes:
                try:
                    members = cpulist(_read(f"node/node{node}/cpulist"))
                except (OSError, KeyError):
                    # Don't infer membership by subtracting other nodes' CPUs.
                    continue
                # Online memory-only nodes have an empty cpulist. A missing or
                # conflicting CPU affects every mask containing it, but a mask
                # made entirely of independently mapped CPUs is still usable.
                for cpu in members & cpus:
                    mapping[cpu] = node if cpu not in mapping else None
            if initial != _online() or not any(n is not None for n in mapping.values()):
                return None
            return _Snapshot(MappingProxyType(mapping), frozenset(memory), initial)
        except (OSError, ValueError, TypeError, KeyError):
            return None


def _matches(raw, allowed):
    """Kernel status may contain both a hexadecimal bitmap and a list."""
    if raw is None:
        return True
    if len(raw) > 9 * (_LIMIT // 32) or not _HEX.fullmatch(raw):
        return False
    bits = bytearray(max(allowed) // 8 + 1)
    for index in allowed:
        bits[index // 8] |= 1 << (index % 8)
    return int.from_bytes(bits, "little") == int(raw.replace(b",", b""), 16)


def placement(status, cpus, snapshot):
    """Return a private per-thread comparison key and disjoint flag, or unknown."""
    if snapshot is None or not cpus or not status or len(status) > _LIMIT:
        return None
    masks = {}
    for key, value in _FIELDS.findall(status):
        if key in masks:
            return None
        masks[key] = value.strip()
    mems = cpulist(masks.get(b"Mems_allowed_list"))
    if (not mems or not mems <= snapshot.memory_nodes
            or cpus != cpulist(masks.get(b"Cpus_allowed_list"))
            or not _matches(masks.get(b"Cpus_allowed"), cpus)
            or not _matches(masks.get(b"Mems_allowed"), mems)):
        return None
    nodes = {snapshot.cpu_nodes.get(cpu) for cpu in cpus}
    # Treat unmapped CPUs and memoryless nodes conservatively. The nearest
    # usable memory node may not be the one owning the logical CPU.
    if not nodes <= snapshot.memory_nodes:
        return None
    return frozenset(cpus), frozenset(mems), nodes.isdisjoint(mems)
