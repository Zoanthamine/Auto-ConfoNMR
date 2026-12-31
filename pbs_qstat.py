"""Interpret a single qstat -f reply."""

import json
import re
import stat
from enum import Enum, auto


class JobState(Enum):
    ACTIVE = auto()
    TERMINAL = auto()
    MISSING = auto()
    UNKNOWN = auto()


_OPENPBS_LINE_LIMIT = 78  # src/cmds/qstat.c: CHAR_LINE_LIMIT
_MISSING = re.compile(r"(?:qstat:\s*)?(?:Unknown|Invalid)\s+Job(?:\s+Id)?\s+(\S+)", re.I)
_DIAGNOSTIC = re.compile(
    r"qstat:|pbs_\w+:|unauthorized|(?:timeout|error|denied|forbidden)(?:$|:)", re.I
)


def valid_job_id(job_id):
    """Only use a qualified, ordinary batch identifier as evidence or a qstat argument."""
    return isinstance(job_id, str) and re.fullmatch(
        r"[0-9]+(?:\.[A-Za-z0-9][A-Za-z0-9_-]*)+", job_id
    ) is not None


def job_record_exists(path):
    """Missing records are optional. Linked or unreadable records are never absent."""
    try:
        parent = path.parent.lstat()
        if (not stat.S_ISDIR(parent.st_mode) or
                getattr(parent, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("Invalid PBS record directory")
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Invalid PBS record file")
    return True


def read_job_record(path):
    """Reject ambiguous identifiers even if a duplicate occurs in a nested row."""
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("Duplicate key in PBS record")
        return data

    if not job_record_exists(path):
        raise FileNotFoundError(path)
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def listed_jobs(returncode, stdout, stderr):
    """Return listed job IDs or None for a failed or unrecognized qstat -u response.

    A listing is a preflight only. Absence from this table never proves a job has ended.
    Accept empty output and the two standard table layouts used by the offline fixtures.
    """
    if (type(returncode) is not int or returncode != 0 or not isinstance(stdout, str)
            or not isinstance(stderr, str) or stderr.strip()):
        return None
    jobs = set()
    lines = [" ".join(raw.split()) for raw in stdout.splitlines() if raw.strip()]
    # Torque prints a bare server label before the long listing. A lone
    # diagnostic ending in a colon is never an empty queue.
    server = None
    if lines and re.fullmatch(r"[A-Za-z0-9][\w.-]*:", lines[0], re.ASCII):
        if (len(lines) < 4 or _DIAGNOSTIC.match(lines[0]) or lines[1] != "Req'd Req'd Elap"
                or lines[2].lower() != "job id username queue jobname sessid nds tsk memory time s time"
                or not re.fullmatch(r"[- ]+", lines[3])):
            return None
        server = lines[0][:-1].casefold()
        lines = lines[4:]
    for line in lines:
        if server and (len(line.split()) != 11 or
                       line.split()[0].partition(".")[2].casefold() != server):
            return None
        if not line or re.fullmatch(r"[- ]+|Server: [\w.-]+|Req'd Req'd Elap", line, re.I):
            continue
        if line.lower() in ("job id name user time use s queue",
                            "job id username queue jobname sessid nds tsk memory time s time"):
            continue
        cells = line.split()
        if len(cells) not in (6, 11) or not valid_job_id(cells[0]) or not re.fullmatch("[A-Z]", cells[-2]):
            return None
        if cells[-2] not in ("C", "F"):
            jobs.add(cells[0])
    return jobs


def _needs_variable(attribute, previous):
    return attribute == "Variable_List" and previous.endswith(",")


def _is_continuation(attribute, previous, indent, line):
    # A tab alone cannot distinguish a folded value from a second record.
    if not attribute or attribute == "job_state" or re.match(r"job_state\b", line, re.I):
        return False
    if _needs_variable(attribute, previous):
        # After a Variable_List comma, UNAUTHORIZED_USER=0 is data. A bare
        # permission error or an assignment embedded in prose is not.
        return re.match(r"[A-Za-z_]\w*=", line) is not None
    # Only accept expanded tabs in the unambiguous assignment case above.
    # Even a single token (e.g. EACCES) may be an independent diagnostic.
    if indent != "\t" or _DIAGNOSTIC.match(line) or not re.fullmatch(r"\S+", line):
        return False
    # A bare error code, localized word or new assignment is ambiguous at
    # a wrap point. Keep explicit Variable_List assignments separate above.
    if line.isidentifier() and (line.isupper() or not line.isascii()):
        return False
    if re.match(r"[\w.-]+=", line):
        return False
    # OpenPBS folds at commas and within long values. A variable already
    # folded onto a tab line may itself continue (for instance PATH).
    return (previous.endswith(",") or len(previous.expandtabs()) > _OPENPBS_LINE_LIMIT
            or (attribute == "Variable_List" and previous.startswith("\t") and "=" in previous))


def classify_job(job_id, returncode, stdout, stderr, *, torque=False):
    """Only an unambiguous terminal or missing job can release a guard."""
    if (not valid_job_id(job_id) or type(returncode) is not int or returncode < 0
            or not isinstance(stdout, str) or not isinstance(stderr, str)):
        return JobState.UNKNOWN
    out, err = stdout, stderr
    if returncode:
        # The registered Torque client reports expired history on stderr
        # with an extra "Error" token. Missing history says nothing about exit.
        if torque and returncode == 153 and out == "":
            message = f"qstat: Unknown Job Id Error {job_id}"
            if err in (message, message + "\n"):
                return JobState.MISSING
        # Never join split words across streams or ignore a second diagnostic.
        messages = [line.strip() for stream in (out, err) for line in stream.splitlines() if line.strip()]
        if len(messages) == 1:
            missing = _MISSING.fullmatch(messages[0])
            if missing and missing[1] == job_id:
                return JobState.MISSING
        return JobState.UNKNOWN

    if err.strip():
        return JobState.UNKNOWN
    return _classify_record(job_id, out)


def _classify_record(job_id, out):
    state = None
    seen_header = False
    field_indent = None
    attribute = None
    previous = ""
    for raw in out.splitlines():
        line = raw.strip()
        if not line:
            continue
        # Preserve the distinction between ordinary fields and a tab (also
        # when expanded to eight spaces) before interpreting any assignment.
        indent = raw[:len(raw) - len(raw.lstrip())]
        if indent in ("\t", " " * 8):
            if not _is_continuation(attribute, previous, indent, line):
                return JobState.UNKNOWN
            previous = raw.rstrip()
            continue
        # A trailing comma promises another variable. A misindented assignment
        # there must not become a top-level job_state.
        if _needs_variable(attribute, previous):
            return JobState.UNKNOWN
        if not re.fullmatch(r" {0,4}", indent):
            return JobState.UNKNOWN
        header = re.fullmatch(r"Job Id:\s*(\S+)", line, re.I)
        if header:
            if seen_header or attribute is not None or header[1] != job_id:
                return JobState.UNKNOWN
            seen_header = True
            continue
        if field_indent is None:
            field_indent = indent
        elif indent != field_indent:
            return JobState.UNKNOWN
        field = re.fullmatch(r"([\w.-]+)\s*=\s*(.*)", line)
        if not field:
            return JobState.UNKNOWN
        attribute = field[1]
        if _DIAGNOSTIC.match(attribute):
            return JobState.UNKNOWN
        previous = raw.rstrip()
        if attribute.lower() == "variable_list" and attribute != "Variable_List":
            return JobState.UNKNOWN
        if attribute.lower() == "job_state":
            if attribute != "job_state" or state is not None or not re.fullmatch(r"[A-Z]", field[2]):
                return JobState.UNKNOWN
            state = field[2]
    if state is None or _needs_variable(attribute, previous):
        return JobState.UNKNOWN
    return JobState.TERMINAL if state in ("C", "F") else JobState.ACTIVE


def queue_matches(requested, actual, record, destinations):
    """For a routed allocation, require both the frozen destination and the original queue."""
    if not destinations:
        return actual == requested
    # Routed qstat is requested with -1. Reject folded/ambiguous records at
    # all three consumers, before interpreting any Variable_List assignment.
    if requested != "pub_cpu" or re.search(r"^(?:\t| {5})", record, re.M):
        return False
    states = re.findall(r"^ {0,4}job_state[ \t]*=[ \t]*([A-Z])[ \t]*$", record, re.M)
    queues = re.findall(r"^ {0,4}queue[ \t]*=[ \t]*(\S+)[ \t]*$", record, re.M)
    variables = re.findall(r"^ {0,4}Variable_List[ \t]*=[ \t]*(.*)$", record, re.M)
    if len(states) != 1 or queues != [actual] or len(variables) > 1:
        return False
    origins = [v.strip() for row in variables for v in row.split(",")
               if re.match(r"(?i)^\s*PBS_O_QUEUE\b", v)]
    if actual == requested:
        return states[0] in ("Q", "H", "W") and origins in ([], ["PBS_O_QUEUE=" + requested])
    return actual in destinations and origins == ["PBS_O_QUEUE=" + requested]


def query_job(job, *, run, executable="qstat", env=None, unfolded=False):
    """The lock and the scheduler use one exact single-job request and parser."""
    if not valid_job_id(job):
        raise ValueError("Invalid PBS job ID")
    options = {} if env is None else {"env": env}
    # Torque folds long attributes at column 78. Request a single line per
    # attribute up front; never re-query or discard diagnostics on failure.
    argv = [executable, "-f", "-1", job] if unfolded else [executable, "-f", job]
    result = run(argv, capture_output=True, text=True, timeout=15, **options)
    return classify_job(job, result.returncode, result.stdout, result.stderr, torque=unfolded), result
