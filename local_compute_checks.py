"""Isolated non-interactive probes, run only after the installed tree is verified."""
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys

APP = Path(__file__).resolve().parent
ROOT = APP.parent
SAMPLE = b"""Conversion fixture
  AutoConfoNMR         3D

  2  1  0  0  0  0  0  0  0  0999 V2000
    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0
    1.2100    0.0000    0.0000 O   0  0  0  0  0  0  0  0  0  0  0  0
  1  2  2  0  0  0  0
M  END
$$$$
"""


def _check(value, reason):
    if not value:
        raise ValueError(reason)


def _run(*command, data=b"", **env):
    result = subprocess.run(command, input=data, capture_output=True, timeout=12, env={**os.environ, **env})
    _check(not result.returncode, "Cannot load " + Path(command[0]).name)
    return result.stdout.decode("utf8", "replace")


def _convert(obabel):
    formats = _run(obabel, "-L", "formats")
    _check(all(re.search("^" + key + " -- ", formats, re.M) for key in ("sdf", "mol2", "xyz")),
           "Missing Open Babel format plugin")
    mol2 = _run(obabel, "-isdf", "-omol2", "--partialcharge", "none", data=SAMPLE)
    _check("@<TRIPOS>MOLECULE" in mol2 and "@<TRIPOS>BOND" in mol2, "Invalid MOL2")
    xyz = _run(obabel, "-imol2", "-oxyz", data=mol2.encode()).splitlines()
    _check(len(xyz) == 4 and xyz[0].strip() == "2", "Unexpected XYZ structure count")
    atoms = [line.split() for line in xyz[2:]]
    _check([a[0] for a in atoms] == ["C", "O"] and
           [[float(x) for x in a[1:]] for a in atoms] == [[0, 0, 0], [1.21, 0, 0]],
           "Format conversion changed atom identities, order or coordinates")
    return dict(formats=["sdf", "mol2", "xyz"], atoms=2, coordinates_preserved=True,
                input_sha256=hashlib.sha256(SAMPLE).hexdigest())


def _libraries(programs):
    paths = set()
    for program in programs:
        env = {"LD_LIBRARY_PATH": str(ROOT / "tools/deps")} if "openbabel" in program.parts else {}
        text = _run("/usr/bin/ldd", program, **env)
        _check("not found" not in text, "Missing shared library for " + program.name)
        found = re.findall(r"^\s*(?:\S+ => )?(/.+?) \(0x[0-9a-f]+\)", text, re.M)
        _check(found, "Cannot determine linked libraries")
        paths.update(found)
    # Include actual native libraries loaded by the Python bindings as well.
    for line in Path("/proc/self/maps").read_text().splitlines():
        parts = line.split(maxsplit=5)
        if len(parts) == 6 and parts[-1].startswith("/") and ".so" in parts[-1]:
            paths.add(parts[-1])
    result = {}
    for path in sorted({Path(name).resolve(strict=True) for name in paths}):
        if path.is_relative_to(ROOT):
            continue  # Already part of the verified application manifest.
        _check(path.is_relative_to("/usr/lib") and path.stat().st_uid == 0
               and not path.stat().st_mode & 0o022, "Unexpected library origin")
        with path.open("rb") as stream:
            result[str(path)] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def probe(selected):
    _check(sys.flags.isolated and sys.flags.dont_write_bytecode and not sys.flags.no_site
           and Path(sys.prefix) == ROOT / "runtime" and Path(sys.executable) == ROOT / "runtime/bin/python3.12"
           and all(Path(x).is_relative_to(ROOT / "runtime") for x in sys.path), "Not private CPython")
    sys.path.insert(0, str(APP))
    import managed_resources
    import managed_unit
    # A malformed envelope exercises the fixed entry without selecting a site,
    # reading any personal data or dispatching a valid operation.
    rejected = json.loads(_run(sys.executable, "-IB", APP / "wsl_entry.py", data=b"{}"))
    _check(rejected.get("error") == "invalid_request", "Unexpected compute entry response")
    _check(managed_unit.matches(managed_unit.current("probe", "probe")), "procfs identity unavailable")
    managed_unit.arm()  # Same pidfd, waitid and subreaper checks as the actual watcher, in this process only.
    resources = managed_resources._limits(dict(budget=dict(limits=dict(reserve_bytes=0))))
    from rdkit import Chem
    from rdkit.Chem import rdFMCS
    import numpy
    import PIL.Image
    if "openpyxl" in selected:
        import openpyxl
        from scipy import special
        # Metadata only for matplotlib. Importing the full GUI stack could write caches.
    versions = dict(python=platform.python_version())
    for package in set(selected) - {"python", "application", "isostat", "shermo", "xtb", "crest", "obabel",
                                    "openbabel-wheel", "openmpi"}:
        versions[package] = metadata.version(package)
    tools = ROOT / "tools"
    programs = [Path(sys.executable), tools / "isostat"]
    if "shermo" in selected:
        programs.append(tools / "bin/Shermo")
    conversion = None
    if "crest" in selected:
        crest = _run(tools / "crest", "--version")
        versions["crest"] = re.search(r"\bVersion (3\.\d+\.\d+)", crest)[1]
        cli = tools / "obabel"
        versions["obabel"] = re.match(r"Open Babel (\d+\.\d+\.\d+)", _run(cli, "-V"))[1]
        wheel, = metadata.distributions(name="openbabel-wheel", path=[str(tools)])
        versions["openbabel-wheel"] = wheel.version
        programs.append(tools / "openbabel/bin/obabel")
        programs.extend(tools / "openbabel/lib/openbabel/3.1.0" / (key + "format.so")
                        for key in ("mdl", "mol2", "xyz"))
        conversion = _convert(cli)
    if "xtb" in selected:
        xtb = _run(tools / "bin/xtb", "--version", XTBPATH=str(tools / "share/xtb"))
        versions["xtb"] = re.search(r"xtb version (\d+\.\d+\.\d+)", xtb)[1]
    return dict(version=(APP / "VERSION").read_text().strip(), python=sys.executable,
                uid=os.getuid(), versions=versions, resources=resources, kernel=platform.release(),
                libraries=_libraries(programs), conversion=conversion,
                procfs=True, cgroup_v2=True, pidfd=True, subreaper=True,
                entry_protocol=rejected["version"])


if __name__ == "__main__":
    print(json.dumps(probe(json.load(sys.stdin)), sort_keys=True))
