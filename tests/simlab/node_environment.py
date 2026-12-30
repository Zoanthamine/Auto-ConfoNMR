"""Disposable SIM-03/04 module trees. All versions and licenses are synthetic."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from site_simulation import PROFILES
from .node_task import member, REQUIRES, VERSIONS


CARDS = {profile.name: profile.card for profile in PROFILES}
PREFIX = "confonmr-sim-nodes-"


def module(name, origin="module"):
    return dict(origin=origin, version=VERSIONS[name], requires=REQUIRES.get(name, []),
                licensed=True, source="synthetic")


def create(root, profile, fault=None):
    member(root)
    card = CARDS[profile]
    for role in ("login", "compute"):
        directory = root / role
        directory.mkdir()
        tools = {name: module(name) for name in ("compiler", "mpi", *card.software)}
        if fault == "personal":
            del tools["crest"]
        if fault == "prerequisite":
            del tools["compiler"]
        if fault == "conflict":
            tools["crest"]["version"] -= 1
        if fault == "license":
            tools["orca"]["licensed"] = False
        if role == "compute":
            if card.node == "mpi-mismatch":
                tools["mpi"]["version"] -= 1
            if fault == "login-only":
                del tools["xtb"]
            if fault == "version":
                tools["crest"]["version"] -= 1
        (directory / "modules.json").write_bytes(json.dumps(tools).encode("ascii"))
    (root / "personal").mkdir()
    if fault == "personal":
        (root / "personal/crest").write_bytes(json.dumps(module("crest", "personal")).encode("ascii"))


def discover(root, role):
    if role not in ("login", "compute"):
        raise ValueError("Unknown node role")
    tools = json.loads(member(root, role + "/modules.json").read_bytes())
    personal = member(root, "personal/crest", optional=True)
    if personal.exists():
        tools["crest"] = json.loads(personal.read_bytes())
    return tools


def issues(tools):
    problems = {}
    for name, version in VERSIONS.items():
        if name not in tools:
            problems[name] = "missing"
        elif tools[name]["version"] != version:
            problems[name] = "version"
        elif not tools[name]["licensed"]:
            problems[name] = "license"
        elif any(dep in problems for dep in tools[name]["requires"]):
            problems[name] = "prerequisite"
    return problems


def repair(root, card):
    """Re-discover on each invocation. No installer or upload command exists."""
    problems = issues(discover(root, "compute"))
    directory = member(root, "personal", directory=True)
    before = set(directory.iterdir())
    if card.install == "personal" and problems == {"crest": "missing"}:
        with (directory / "crest").open("xb") as target:
            target.write(json.dumps(module("crest", "personal")).encode("ascii"))
    return sorted(path.name for path in set(directory.iterdir()) - before)


def sample(profile, fault=None):
    with TemporaryDirectory(prefix=PREFIX) as tmp:
        root = Path(tmp)
        card = CARDS[profile]
        create(root, profile, fault)
        login = discover(root, "login")
        compute = discover(root, "compute")
        installed = repair(root, card)
        retry = repair(root, card)
        after = discover(root, "compute")
        remaining = issues(after)
        modes = ["view"]
        if not {"python", "crest", "xtb"}.intersection(remaining):
            modes.append("quick")
            if not remaining:
                modes.append("refine")
        return dict(policy=card.install, login=login, compute=compute, issues=issues(compute),
                    installed=installed, retry_installed=retry, after=after,
                    remaining=remaining, modes=modes,
                    orca_uploads=sum(p.name == "orca" for p in (root / "personal").iterdir()))
