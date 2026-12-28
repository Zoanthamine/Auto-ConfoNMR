"""Explicit Linux ORCA water single points for a preflighted user-selected site."""

from collections.abc import Mapping
from decimal import Decimal
import hashlib
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time


VERSION = "7.0.0"
THREADS = dict(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
WATER = """! B97-3c SP TightSCF
%maxcore 768
{parallel}* xyz 0 1
O  0.000000  0.000000 0.000000
H  0.758602  0.000000 0.504284
H -0.758602  0.000000 0.504284
*
"""


def parse_water(text, n):
    """Check the actual ORCA log, not echoed input or the launcher version."""
    if re.findall(r"Program Version\s+(\S+)", text) != [VERSION]:
        raise ValueError(f"Expected ORCA {VERSION}")
    normal = re.search(r"^[ \t*]*ORCA TERMINATED NORMALLY[ \t*\r]*$", text, re.M)
    if not normal or text.count("ORCA TERMINATED NORMALLY") != 1 or re.search(
        r"SCF (?:NOT CONVERGED|DID NOT CONVERGE)|error termination|aborting the run", text, re.I
    ):
        raise ValueError("ORCA run incomplete or failed")

    # Serial ORCA omits the banner. Parallel modules can each print one.
    markers = re.findall(r"Program running with\s+(\d+)\s+parallel MPI-processes", text)
    expected = set() if n == 1 else {str(n)}
    if len(markers) != text.count("parallel MPI-processes") or set(markers) != expected:
        raise ValueError(f"Inconsistent MPI evidence for {n} process(es)")

    energy = re.search(r"^[ \t]*FINAL SINGLE POINT ENERGY[ \t]+(\S+)[ \t\r]*$", text, re.M)
    if not energy or text.count("FINAL SINGLE POINT ENERGY") != 1 or energy.end() > normal.start():
        raise ValueError("Expected one final energy before normal termination")
    value = energy[1].upper().replace("D", "E")
    number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:E[+-]?\d{1,3})?"
    if not re.fullmatch(number, value) or not math.isfinite(float(value)):
        raise ValueError("Invalid final energy")
    return dict(processes=n, version=VERSION, mpi_markers=list(map(int, markers)), energy_Eh=value)


def _single_point(driver, directory, env, n, timeout):
    work = directory / f"pal{n}"
    work.mkdir()
    inp, log = work / "water.inp", work / "water.log"
    parallel = "" if n == 1 else f"%pal nprocs {n} end\n"
    payload = WATER.format(parallel=parallel).encode("ascii")
    inp.write_bytes(payload)
    started = time.monotonic()
    with log.open("xb") as out:
        # The driver invokes MPI itself. Keep its entire group under the deadline.
        proc = subprocess.Popen([str(driver), inp.name], cwd=work, env=env, start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        try:
            status = proc.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            if isinstance(exc, KeyboardInterrupt):
                raise
            raise ValueError(f"ORCA timed out in {work}") from exc
    if status:
        raise ValueError(f"ORCA exited with status {status} in {work}")
    if log.stat().st_size > 2 * 1024 * 1024:
        raise ValueError(f"Unexpectedly large water log in {work}")
    raw = log.read_bytes()
    row = parse_water(raw.decode("utf-8", errors="replace"), n)
    row.update(input=str(inp.relative_to(directory)), log=str(log.relative_to(directory)),
               input_sha256=hashlib.sha256(payload).hexdigest(), log_sha256=hashlib.sha256(raw).hexdigest(),
               seconds=round(time.monotonic() - started, 3), exit_code=status)
    return row


def run_water(orca, directory, *, env, confirmed=False, timeout=120):
    """Run a fresh 1/2/4 series only after separate confirmation and MPI checks."""
    if confirmed is not True:
        raise ValueError("Explicit confirmation required for the ORCA water test")
    if sys.platform != "linux":
        raise ValueError("Run the ORCA water test on the selected Linux host")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Expected a finite positive timeout")
    if not isinstance(env, Mapping) or not all(env.get(name) == value for name, value in THREADS.items()):
        raise ValueError("Single-thread OpenMP and BLAS settings required")
    try:
        driver, root = Path(orca), Path(directory)
    except TypeError as exc:
        raise ValueError("Expected an ORCA driver and a fresh output path") from exc
    try:
        if not driver.is_absolute() or not driver.is_file() or not os.access(driver, os.X_OK):
            raise ValueError("Expected an absolute path to an executable ORCA driver")
        if not root.is_absolute():
            raise ValueError("Expected an absolute output directory")
        root.mkdir(mode=0o700)
        results = [_single_point(driver, root, env, n, timeout) for n in (1, 2, 4)]
    except OSError as exc:
        raise ValueError(f"Cannot run water test in a fresh directory {root}: {exc}") from exc
    energies = [Decimal(row["energy_Eh"]) for row in results]
    span = max(energies) - min(energies)
    if span >= Decimal("1e-7"):
        raise ValueError(f"Water energy span {span} Eh must be below 1e-7 Eh")
    return dict(driver=str(driver), threads=THREADS.copy(), results=results, energy_span_Eh=str(span))
