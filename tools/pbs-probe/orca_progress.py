"""Read only explicit ORCA progress markers, never infer times from log flushes."""
import re

from probe import ORCA_MODULES


_LINE_LIMIT = 512
_EVENT_LIMIT = 32
_HEADERS = {
    b"scf iterations": "scf_iterations_header",
    b"the optimization has converged": "optimization_converged",
    b"vibrational frequencies": "vibrational_frequencies",
    b"chemical shielding summary (ppm)": "shielding_summary",
    b"orca terminated normally": "normal_termination",
}
_CYCLE = re.compile(rb"geometry optimization cycle ([1-9]\d{0,6})")
_CONVERGED = re.compile(rb"scf converged after ([1-9]\d{0,6}) cycles?")
_SMART_CONVERGED = re.compile(rb"smartscf converged after ([1-9]\d{0,6}) macroiterations?")
_NUMBER = rb"\d{1,12}(?:\.\d{1,9})?"
_TIME = re.compile(
    rb"total (scf|gradient) time: "
    rb"(?:(\d{1,6}) days? (\d{1,2}) hours? (\d{1,2}) min(?:utes?)? )?"
    rb"(" + _NUMBER + rb") sec(?:onds?)?(?: (\d{1,3}) msec)?"
)
_MODULE = re.compile(
    rb"([a-z][a-z -]{0,70}?) ?\.\.\. ?(" + _NUMBER + rb") sec"
    rb"(?: \(= ?" + _NUMBER + rb" min\))?(?: " + _NUMBER + rb" ?%)?"
)


class Progress:
    """One contiguous log stream. Recreate after a gap or a change of driver."""

    def __init__(self, skip_partial=False):
        self._discard = skip_partial
        self._tail = b""
        self._table = False

    def _line(self, raw):
        raw = raw.removesuffix(b"\r").strip(b" \t*")
        # Skip common numeric tables (coordinates, orbital data, SCF iterations).
        if not self._table and not raw[:1].isalpha():
            return
        if re.search(rb"[^\t -~]", raw):
            self._table = False
            return
        line = b" ".join(raw.lower().split())
        if not line or not line.strip(b"-="):
            return
        if line == b"timings for individual modules:":
            self._table = True
            return
        if self._table:
            match = _MODULE.fullmatch(line)
            if match:
                module = ORCA_MODULES.get(match[1].decode("ascii"))
                if module:
                    return dict(event="module_time", module=module, seconds=float(match[2]))
                return
            self._table = False
        if line in _HEADERS:
            return dict(event=_HEADERS[line])
        if match := _CYCLE.fullmatch(line):
            return dict(event="geometry_cycle", cycle=int(match[1]))
        if match := _CONVERGED.fullmatch(line):
            return dict(event="scf_converged", cycles=int(match[1]))
        if match := _SMART_CONVERGED.fullmatch(line):
            return dict(event="smartscf_converged", macroiterations=int(match[1]))
        if match := _TIME.fullmatch(line):
            kind, days, hours, minutes, seconds, ms = match.groups()
            total = float(seconds)
            if days is not None:
                if int(hours) >= 24 or int(minutes) >= 60 or total >= 60:
                    return
                total += int(days) * 86400 + int(hours) * 3600 + int(minutes) * 60
            if ms is not None:
                if b"." in seconds:
                    return
                total += int(ms) / 1000
            return dict(event="scf_time" if kind == b"scf" else "gradient_time", seconds=total)

    def feed(self, raw):
        """Accept appended bytes. A partial/overlong line never becomes a marker."""
        events = []
        start = 0
        while start < len(raw):
            end = raw.find(b"\n", start)
            stop = end if end >= 0 else len(raw)
            if self._discard or len(self._tail) + stop - start > _LINE_LIMIT:
                self._discard = end < 0
                self._tail = b""
                self._table = False
            elif end < 0:
                self._tail += raw[start:stop]
            else:
                event = self._line(self._tail + raw[start:stop])
                self._tail = b""
                if event:
                    if len(events) < _EVENT_LIMIT:
                        events.append(event)
                    else:
                        events[-1] = dict(event="truncated")
            start = stop + 1
        return events
