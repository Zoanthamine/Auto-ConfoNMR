"""Trusted host composition for the read-only task page. No project-selected providers."""
from datetime import datetime, timezone

from native_task_reader import NativeReader
from task_page import render
from task_query import Capability, observe


def _utc():
    return datetime.now(timezone.utc)


class _Host:
    def __init__(self, capability, source, reader, clock):
        self._capability = capability
        self._source = source
        self._reader = reader
        self._clock = clock

    def query(self, request):
        return observe(request, capability=self._capability, reader=self._reader, source=self._source,
                       now=self._clock(), by_attempt=getattr(self._capability, "scheduler", None) == "managed")

    page = staticmethod(render)


def bind_native(capability, record, *, clock=_utc):
    """Only a direct, pre-registered Linux ledger. No channel initialization."""
    enabled = (isinstance(capability, Capability)
               and (capability.channel, capability.scheduler) == ("direct", "managed"))
    return _Host(capability, "native", NativeReader(record, clock=clock) if enabled else None, clock)


def bind_memory(capability, reader, *, clock=_utc):
    """Offline contract replay only. No WSL, SSH or scheduler implementation."""
    enabled = (isinstance(capability, Capability)
               and (capability.channel, capability.scheduler) in (("direct", "managed"), ("ssh", "pbs")))
    return _Host(capability, "memory", reader if enabled else None, clock)
