"""Check actual staged application trees, including unexpected or substituted members."""
from hashlib import sha256
import json
from pathlib import Path
import re
import stat
import tempfile

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "distribution"
FORBIDDEN = re.compile(
    rb'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|(?:ssh-ed25519|ssh-rsa)\s+AAAA'
    rb'|(?:lab\.invalid|\.pbs\.test)\b|SIMULATION_ONLY|simlab[./\\]|confonmr-sim-[\w]+'
    rb'|(?:ssh|sftp)://(?:localhost|127\.0\.0\.1|\[::1\])', re.I)
ROLES = ("desktop", "remote", "snapshot")


def manifest(role):
    if role not in ROLES:
        raise ValueError("unrecognized distribution")
    files = json.loads((DIST / "manifests" / (role + ".json")).read_bytes())
    index = json.loads((DIST / "file-index.json").read_bytes())
    names = files['files'] + files.get('pbs_extra', [])
    if (not names or len(set(names)) != len(names) or any(
            not re.fullmatch(r'[\w./-]+', name) or name.startswith(('/', 'tests/', 'config/'))
            or '..' in name.split('/') for name in names)):
        raise ValueError("unreviewed inventory")
    return {name: index[name] for name in names}


def check_tree(root, expected):
    """No path in an untrusted extra directory is followed."""
    def inspect(path):
        meta = path.lstat()
        if getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("reparse point")
        if stat.S_ISDIR(meta.st_mode):
            return True
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
            raise ValueError("link or special member")
        return False

    if not inspect(root):
        raise ValueError("package root")
    parents = {p.as_posix() for name in expected for p in Path(name).parents}
    seen = set()
    stack = [root]
    while stack:
        for member in stack.pop().iterdir():
            rel = member.relative_to(root).as_posix()
            if inspect(member):
                if rel not in parents:
                    raise ValueError("extra directory")
                stack.append(member)
                continue
            if member.stem.casefold() in {"qstat", "qsub", "qdel"}:
                raise ValueError("queue double")
            if rel not in expected:
                raise ValueError("extra member")
            data = member.read_bytes()
            digest = sha256(data).hexdigest()
            if FORBIDDEN.search(data) or re.search(rb"sim-cpu|pbs-sim-v1|mpi-mismatch|test-register", data):
                raise ValueError("simulation residue")
            if expected[rel] != {"sha256": digest, "bytes": len(data)}:
                raise ValueError("member changed")
            seen.add(rel)
    if seen != set(expected):
        raise ValueError("missing member")
    return len(seen)


def replay():
    from runtime_files import _read_member
    from cluster_config import load_site
    from test_pbs_submission import site_config

    evidence = {}
    clients = {"pbs_" + name + ".py" for name in (
        "access", "environment", "resources", "project", "dispatch", "monitor",
        "release", "delivery", "wizard", "panel", "inspection", "ssh", "probe", "readonly",
        "live", "live_panel", "live_contract", "live_ssh", "material", "gateway",
        "station", "preflight", "site_policy", "live_status", "report_site", "report_library", "reports")}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for role in ROLES:
            expected = manifest(role)
            if clients.intersection(expected) != (clients if role == "desktop" else set()):
                raise ValueError("PBS client allocation differs from the reviewed inventory")
            kernel = {"v62_protocol.py", "v62_geometry.py", "v62_proxy.py", "v62_dft_funnel.py"}
            setup = {"v62_request.py", "v62_setup.py"}
            gui = {"v62_desktop.py", "studio_assets/pbs-plan.js", "studio_assets/model-setup.js"}
            approved = {"snapshot": kernel, "remote": kernel | setup, "desktop": kernel | setup | gui}
            if (kernel | setup | gui).intersection(expected) != approved[role]:
                raise ValueError("V6.2 files differ from their approved distribution roles")
            package = root / role
            for name in expected:
                dest = package / name
                dest.parent.mkdir(exist_ok=True, parents=True)
                dest.write_bytes(_read_member(ROOT, name))
            evidence[role] = check_tree(package, expected)
        # Change a file already in the manifest to ensure membership alone is insufficient.
        sample = root / "desktop" / "LICENSE"
        original = sample.read_bytes()
        failures = {}
        expected = manifest("desktop")
        for label, marker in (("address", b"sftp://127.0.0.1:10000"),
                              ("key", b"-----BEGIN OPENSSH " + b"PRIVATE KEY-----\ninvalid"),
                              ("marker", b"SIMULATION_ONLY"), ("queue", b"stub")):
            target = sample if label != 'queue' else sample.parent / 'qsub'
            target.write_bytes(marker)
            try:
                check_tree(sample.parent, expected)
            except ValueError as exc:
                failures[label] = str(exc)
            else:
                raise AssertionError(label)
            finally:
                if target == sample:
                    sample.write_bytes(original)
                else:
                    target.unlink()
        check_tree(sample.parent, expected)
        config = root / "cluster.json"
        site = site_config(root)
        config.write_text(json.dumps(site), encoding="utf8")
        load_site(config)
        site["projects_root"] = str(root / "confonmr-sim-test" / "shared")
        config.write_text(json.dumps(site), encoding="utf8")
        try:
            load_site(config)
        except ValueError as exc:
            if "模拟测试目录" not in str(exc):
                raise
            failures["config"] = "reserved root"
        else:
            raise AssertionError("simulation root accepted")
    return {"packages": evidence, "rejections": failures}
