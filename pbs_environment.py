"""PBS task-scoped environment selection from supplied, reviewed metadata only."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re

from task_requirements import requirements


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode("utf8")).hexdigest()


def required(mode):
    """A fixed ensemble already contains the output of the sampler."""
    if mode not in ("quick", "fixed", "refine", "ecd"):
        raise ValueError("Unsupported PBS task")
    modules = dict(base="conformers" if mode == "quick" else "nmr",
                   conformer_weight="gfn2_energy" if mode == "quick" else "free_energy",
                   coupling=False, ecd=mode == "ecd", ecd_methods=["01", "02"])
    sampling = mode != "fixed"
    needs = requirements(modules, sampling=sampling, project_report=True)
    packages = ["python", *needs["packages"]]
    if sampling:
        packages.extend(("xtb", "xtb-data", "obabel-formats"))
    if mode != "quick":
        packages.extend(("compiler", "calibration"))
    return tuple(packages) + needs["tools"] + needs["templates"]


SOURCES = ("verified", "module", "personal", "selected")
ALIASES = {"mpi": "openmpi", "orca-wrapper": "orca"}
_SCOPE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,99}")


@dataclass(frozen=True)
class Tool:
    name: str
    version: str
    module: str
    location: str
    source: str
    digest: str
    requires: tuple[str, ...] = ()
    abi: str = ""
    arch: str = "x86_64"
    licensed: bool = True
    loadable: bool = True
    approved: bool = True

    def __post_init__(self):
        if (self.source not in SOURCES or type(self.requires) is not tuple
                or any(not _SCOPE.fullmatch(field) or field in (".", "..")
                       for field in (self.name, self.version, self.module, *self.requires))
                or not re.fullmatch(r"[0-9a-f]{64}", self.digest)
                or any(not _SCOPE.fullmatch(part) for part in self.location.split("/"))):
            raise ValueError("Invalid software metadata")

    @property
    def canonical(self):
        return ALIASES.get(self.name, self.name)


def discover(mode, inventory, *, versions, scope, checked, choose=None, previous=(), hidden=()):
    """Choose one compatible combination. A verified record must still match.

    Only selected entries affect the fingerprint, not unrelated modules or
    timestamps. The returned menu is for display; none of its fields is executed.
    """
    names = required(mode)
    choose = choose or {}
    if not choose.keys() <= set(names):
        raise ValueError("Unknown requested tool")
    indexed = {}
    for tool in inventory:
        if type(tool) is not Tool:
            raise ValueError("Unreviewed inventory item")
        if tool.canonical not in names:
            continue
        key = (tool.canonical, tool.module)
        if key in indexed:
            raise ValueError("Ambiguous software provider")
        indexed[key] = tool

    def issue(tool):
        name = tool.canonical
        if tool.approved is not True or tool.licensed is not True:
            return "permission"
        if tool.source == "verified" and fingerprint([scope, asdict(tool)]) not in previous:
            return "stale"
        if tool.arch != "x86_64" or tool.version != versions.get(name):
            return "architecture/version"
        if tool.loadable is not True:
            return "libraries"
        if name in ("orca", "openmpi") and not tool.abi:
            return "mpi-build"
        if name in choose and tool.module != choose[name]:
            return "not-selected"
        return ""

    rejected = {key: issue(tool) for key, tool in indexed.items()}
    possible = {}
    for name in names:
        options = (tool for key, tool in indexed.items() if key[0] == name and not rejected[key])
        possible[name] = sorted(options, key=lambda t: (SOURCES.index(t.source), t.module))

    # Resolve module prerequisites in dependency order. A broken combination
    # cannot shadow a usable, lower-priority provider.
    selected = {}

    def resolve(name, chain=()):
        if name in chain or name not in possible:
            return False
        if name in selected:
            return True
        for item in possible[name]:
            saved = selected.copy()
            if all(resolve(dep, (*chain, name)) for dep in item.requires):
                selected[name] = item
                return True
            selected.clear()
            selected.update(saved)
        return False

    if "orca" in names:
        for orca in possible["orca"]:
            pair = [item for item in possible["openmpi"] if item.abi == orca.abi]
            possible_copy = possible.copy()
            possible.update(orca=[orca], openmpi=pair)
            ok = resolve("openmpi") and resolve("orca")
            possible = possible_copy
            if ok:
                break
            selected.clear()
        if "orca" not in selected:
            # Never silently fall back to an incompatible runtime.
            possible["orca"] = []
    for name in names:
        resolve(name)

    menu = []
    for key, tool in indexed.items():
        name = tool.canonical
        reason = rejected[key]
        if not reason and selected.get(name) != tool:
            if name in ("openmpi", "orca") and ("orca" not in selected or tool.abi != selected["orca"].abi):
                reason = "mpi-build"
            else:
                reason = "lower-priority" if name in selected else "prerequisite"
        if tool.approved is True:
            menu.append(dict(**asdict(tool), reason=reason or "selected"))

    picked = [asdict(t) for t in selected.values()]
    missing = [name for name in names if name not in selected]
    return dict(mode=mode, menu=menu, scope=scope, checked=checked,
                order=[tool.module for tool in selected.values()], selected=picked, missing=missing,
                unavailable={name: "hidden" if name in hidden else "missing" for name in missing},
                environment=fingerprint([scope, mode, picked]), node_status="pending")


@dataclass(frozen=True)
class Package:
    tool: Tool
    size: int
    source: str

    def __post_init__(self):
        if (self.source not in ("mirror", "offline", "restricted") or self.tool.source != "personal"
                or self.tool.approved is not True or self.tool.licensed is not True
                or type(self.size) is not int or self.size < 1
                or (self.source == "restricted") != (self.tool.canonical == "orca")):
            raise ValueError("Unapproved package source")


def installation(discovery, packages, *, versions, private, mirror, transfer, license_confirmed):
    """Preview changes without fetching, installing or opening the supplied files."""
    changes, blocked = [], []
    selected = [Tool(**record) for record in discovery["selected"]]
    offered = [pack.tool for name, pack in packages.items() if name in discovery["missing"]
               and type(pack) is Package and name == pack.tool.canonical]
    after = discover(discovery["mode"], selected + offered, versions=versions,
                     scope=discovery["scope"], checked=discovery["checked"],
                     previous=[fingerprint([discovery["scope"], asdict(t)]) for t in selected])
    for name in discovery["missing"]:
        package = packages.get(name)
        if (private is not True or name in after["missing"] or type(package) is not Package
                or package.tool.canonical != name
                or (package.source == "mirror" and mirror is not True)
                or (package.source != "mirror" and transfer is not True)
                or (package.source == "restricted" and license_confirmed is not True)):
            blocked.append(name)
            continue
        changes.append(dict(name=name, bytes=package.size, digest=package.tool.digest,
                            module=fingerprint(asdict(package.tool)),
                            direction="site-local" if package.source == "mirror" else "to-site",
                            source=package.source))
    size = sum(change["bytes"] for change in changes)
    return dict(environment=discovery["environment"], reuse=discovery["order"],
                changes=changes, blocked=blocked, download_bytes=size, peak_bytes=2 * size,
                permission="private-only", cleanup="new staging only",
                destination="private/runtime/" + fingerprint([discovery["environment"], changes]))


def install(plan, packages, payloads, store, *, confirmation):
    """The desktop recomputes the plan from current policy immediately before use.

    Keep the previously active version untouched. The store is a private,
    create-only version store injected by the trusted host.
    """
    if confirmation != fingerprint(plan) or plan["blocked"]:
        raise PermissionError("Review the current PBS changes")
    if not plan["changes"]:
        return []
    if (store.writable is not True or store.allowed_node is not True
            or store.available < plan["peak_bytes"]):
        raise PermissionError("Verify private storage and installation policy")
    contents = {}
    for change in plan["changes"]:
        name = change["name"]
        data = payloads.get(name)
        package = packages[name]
        if (type(data) is not bytes or len(data) != change["bytes"]
                or sha256(data).hexdigest() != change["digest"]
                or package.tool.digest != change["digest"] or package.source != change["source"]
                or package.tool.canonical != name or fingerprint(asdict(package.tool)) != change["module"]):
            raise ValueError("Package does not match the reviewed preview")
        contents[name] = data
    return store.stage_version(plan["destination"], contents)
