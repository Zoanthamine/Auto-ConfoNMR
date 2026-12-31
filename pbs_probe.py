"""Self-contained, stdlib-only login probe delivered to the selected Python's stdin.

No site modules or configuration code are imported. The only subprocess is a
bounded read of PBS metadata. There is deliberately no command line interface.
"""
from hashlib import sha256
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import sysconfig


def _unique(items):
    data = dict(items)
    if len(data) != len(items):
        raise ValueError("Ambiguous site record")
    return data


def _config(source):
    path = source / "config/cluster.json"
    if not path.exists():
        return {}
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 256*1024
            or path.resolve() != path):
        raise ValueError("Unexpected configuration file")
    return json.loads(path.read_bytes(), object_pairs_hook=_unique)


def _queue_state(reply, approved):
    if reply.returncode or reply.stderr or len(reply.stdout) > 65536:
        return "unknown", "unknown"
    lines = [x.strip() for x in reply.stdout.splitlines() if x.strip()]
    if (not lines or lines[0] != "Queue: pub_cpu" or
            any(not re.fullmatch(r"[A-Za-z0-9_.-]+\s*=\s*.*",x) for x in lines[1:])):
        return "unknown", "unknown"
    pairs = [tuple(s.strip() for s in line.split("=",1)) for line in lines[1:]]
    if len(pairs) != len(dict(pairs)):
        return "unknown", "unknown"
    fields = dict(pairs)
    if not all(fields.get(k) in ("True","False") for k in ("enabled","started")):
        return "unknown", "unknown"
    if "False" in (fields["enabled"],fields["started"]):
        return "disabled", "unknown"
    if fields.get("queue_type") == "Execution":
        return "execution","direct"
    if fields.get("queue_type") != "Route":
        return "unknown", "unknown"
    targets = [item.strip() for item in fields.get("route_destinations","").split(",")]
    if not all(re.fullmatch(r"[A-Za-z0-9][\w.-]*",q,re.ASCII) for q in targets):
        return "route","unknown"
    matched = (type(approved) is list and len(set(approved)) == len(approved)
               and set(targets) == set(approved))
    return "route", "matched" if matched else "mismatch"


def _scheduler(client, site, server):
    s = site.get("scheduler",{})
    env = dict(os.environ,LC_ALL="C")
    # Match the project gateway. Omission selects the client default.
    env.pop("PBS_SERVER", None)
    if server:
        env["PBS_SERVER"] = server
    def query(*args):
        return subprocess.run([client,*args],stdin=subprocess.DEVNULL,env=env,
                              text=True,capture_output=True,timeout=7)
    version = "unknown"
    try:
        v = query("--version")
        # Some Torque clients report a successful --version on stderr.
        line = (v.stdout or v.stderr).strip() if not (v.stdout and v.stderr) else ""
        m = re.fullmatch(r"(?:(?:pbs_|Torque )?version[: =]+)?([0-9]{1,3}(?:\.[0-9]{1,3}){1,3})"
                         r"(?:\nCommit: [a-f0-9]{40})?",line,re.I)
        if v.returncode == 0 and m:
            version = m[1]
    except (OSError,subprocess.SubprocessError,UnicodeError):
        pass
    approved = s.get("torque_execution_queues")
    family = "torque" if approved else "pbs" if s.get("type") == "pbs" else "unknown"
    if (s.get("type") != "pbs" or s.get("queue") != "pub_cpu"
            or s.get("node_resource") not in ("nodes=1:ppn={cores}", "select=1:ncpus={cores}")):
        return family, version, "unsupported" if s else "unknown", "unknown"
    try:
        # Torque folds state_count even for a four-line queue policy.
        flags = ("-f","-Q","-1") if approved else ("-f","-Q")
        return family, version, *_queue_state(query(*flags,"pub_cpu"),approved)
    except (OSError,subprocess.SubprocessError,UnicodeError):
        return family, version, "unknown", "unknown"


def _directory(raw):
    if not raw:
        return "unknown",0
    folder = Path(raw).expanduser()
    if not folder.is_absolute() or folder.is_symlink():
        return "unknown",0
    try:
        info = folder.stat()
        if not stat.S_ISDIR(info.st_mode):
            return "missing",0
        private = info.st_uid == os.geteuid() and not info.st_mode & 0o077
        return "private" if private else "visible", shutil.disk_usage(folder).free // 2**30
    except FileNotFoundError:
        return "missing",0
    except OSError:
        return "unknown",0


def _tools(source, site, names):
    sw = site.get("software",{})
    prefix = Path(sys.executable).parent.parent
    py_paths = {str(prefix / "lib" / ("python%d.%d" % sys.version_info[:2]) / "site-packages")}
    if not (prefix / "pyvenv.cfg").exists():
        py_paths.update(sysconfig.get_path(n) for n in ("purelib","platlib"))
    packages = {str(d.name).lower() for d in importlib.metadata.distributions(path=sorted(py_paths))}
    bundle = Path(site["resource_bundle"]).expanduser() if site.get("resource_bundle") else None
    extra = [v for v in site.get("path_prepend",()) if Path(v).is_absolute()]
    paths = os.pathsep.join(extra + os.get_exec_path())
    def executable(name):
        raw = sw.get(name,name)
        return shutil.which(os.path.expanduser(raw),path=paths)

    def visible(name):
        if name == "python":
            return not site or os.path.realpath(sys.executable) == os.path.realpath(
                os.path.expanduser(site.get("python","")))
        if name in ("numpy","rdkit","openpyxl","matplotlib","scipy"):
            return name in packages or (name=="rdkit" and "rdkit-pypi" in packages)
        if name == "isostat":
            return (bundle / "isostat").is_file() and os.access(bundle / "isostat",os.X_OK) if bundle else None
        if name == "openmpi":
            if not sw.get(name):
                return None
            root = Path(sw[name]).expanduser()
            return (os.access(root / "bin/mpirun",os.X_OK)
                    and any((root / lib / "libmpi.so").is_file() for lib in ("lib","lib64")))
        if name == "xtb-data":
            bases = [Path(x) for x in os.environ.get("XTBPATH","").split(os.pathsep) if x]
            if bundle:
                bases.append(bundle / "share/xtb")
            return True if any((p / "param_gfn2-xtb.txt").is_file() for p in bases) else None
        if name == "compiler":
            return bool(shutil.which("gcc",path=paths))
        if name == "calibration":
            return (source / "profiles/v5_orca7/v5_registry.json").is_file()
        if name == "obabel-formats":
            # Read the installed plugin inventory. Loading a module and testing
            # format conversion remain separate checks in the compute workflow.
            program = executable("obabel")
            if not program:
                return None
            root = Path(program).resolve().parent.parent
            folders = ([Path(os.environ["BABEL_LIBDIR"])] if os.environ.get("BABEL_LIBDIR")
                       else [root / lib / "openbabel" for lib in ("lib","lib64")])
            for folder in folders:
                for path in [folder, *folder.glob("[0-9]*")]:
                    if all((path / (n+"format.so")).is_file() for n in ("mdl","mol2","xyz")):
                        return True
            return None
        if name in ("orca","crest","obabel","shermo","xtb"):
            return bool(executable(name))
        if name.endswith((".ini",".inp")):
            return (source / "resources" / name).is_file()
        return None
    tools = {}
    for name in names:
        state = visible(name)
        tools[name] = "visible" if state else "unknown" if state is None or site.get("modules") else "missing"
    return tools


def main(request):
    import pwd
    user = pwd.getpwuid(os.geteuid()).pw_name
    if (os.geteuid() == 0 or os.getuid() != os.geteuid() or os.environ.get("SSH_AUTH_SOCK")
            or not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode
            or sha256(user.encode()).hexdigest() != request["account"]):
        raise SystemExit(40)
    client = shutil.which("qstat")
    data = dict(schema=1,identity=True,client=bool(client))
    if request["mode"] != "identity" and client:
        base = Path.home().resolve()
        source = base / request["installation"]
        if not source.is_relative_to(base) or source.resolve() != source:
            raise SystemExit(41)
        site = _config(source)
        family,version,queue,route = _scheduler(client,site,request["server"])
        storage,free = _directory(site.get("projects_root"))
        scratch,_ = _directory(site.get("scratch_root"))
        arch = os.uname().machine
        publication = {"private_reserved":"reserved","exclusive":"exclusive"}.get(
            site.get("pbs_publication","exclusive"),"unknown") if site else "unknown"
        optional = [] if request["mode"] == "quick" else ["scipy"]
        tools = _tools(source,site,request["tools"] + optional)
        data.update(mode=request["mode"],python="%d.%d.%d" % sys.version_info[:3],
                    arch=arch if arch in ("x86_64","aarch64") else "other",
                    scheduler=family,version=version,queue=queue,route=route,
                    storage=storage,scratch="visible" if scratch=="private" else scratch,
                    publication=publication,available_gib=free,
                    optional={name:tools.pop(name) for name in optional},tools=tools)
    print(json.dumps(data,sort_keys=True))
