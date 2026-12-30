"""Synthetic desktop host for the PBS site policies. No socket or execution path."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from pbs_access import Access, ENTRY, Handshake, OPERATIONS, Operation, Registration, Storage
from pbs_environment import Tool, discover, fingerprint, install, installation, required
from pbs_resources import Policy, preview, verify_node
from resource_budget import GIB
from .node_environment import CARDS, module
from .node_task import VERSIONS as NODE_VERSIONS


PIN = fingerprint("registered host")
BOOTSTRAP = b"synthetic private entry"
ABI = "linux-x64-openmpi418"
VERSIONS = dict.fromkeys(set(required("quick") + required("ecd")), "1")
VERSIONS.update({("openmpi" if name == "mpi" else name): str(version)
                 for name, version in NODE_VERSIONS.items()})
POLICIES = {
    "pub_cpu": Policy("pub_cpu", "nodes", 8, 32, 4320, 2, 12, permitted=True, verified=True),
    "sim-cpu": Policy("sim-cpu", "select-mpi", 8, 32, 60, 2, 12,
                      account="test-budget", permitted=True, verified=True),
    "sim-view": Policy("sim-view", "select", 4, 32, 60, 1, 0),
}


def catalog(tools):
    """Translate S04 login/compute records; add synthetic library and template manifests."""
    result = []
    for name, version in sorted(VERSIONS.items()):
        label = "mpi" if name == "openmpi" else name
        if label in NODE_VERSIONS:
            if label not in tools:
                continue
            value = tools[label]
            source, version = value["origin"], str(value["version"])
            requires = tuple("openmpi" if n == "mpi" else n for n in value["requires"])
        else:
            source, value = "module", dict(source="synthetic", licensed=True)
            requires = ("python",) if name in ("numpy", "rdkit", "openpyxl", "matplotlib") else ()
        result.append(Tool(label, version, label + "-" + version, source + "/" + label, source,
                           fingerprint([name, version, value]), requires,
                           ABI if name in ("openmpi", "orca") else "",
                           licensed=value["licensed"], approved=value["source"] == "synthetic"))
    return result


def inventory(profile="complete"):
    return {name: module(name) for name in ("compiler", "mpi", *CARDS[profile].software)}


class Channel:
    def __init__(self, peer):
        self.peer = peer
        self.open = True
        self.entries = {}

    def handshake(self):
        if not self.open:
            raise ConnectionError("offline")
        return self.peer

    def install_entry(self, version, data):
        if not self.open or version in self.peer.versions or data != BOOTSTRAP:
            raise PermissionError("Private entry cannot be replaced")
        self.entries[version] = data
        self.peer = replace(self.peer, versions=(*self.peer.versions, version))

    def close(self):
        self.open = False


class SiteWizard:
    def __init__(self, site="lab.invalid", owner="pbs-user", project="sample", queue="pub_cpu"):
        if site != "lab.invalid" or owner != "pbs-user" or queue not in POLICIES:
            raise ValueError("Only registered simulation profiles are supported")
        self.site, self.owner, self.project, self.queue = site, owner, project, queue
        self.clock = 1
        registered = Registration(site, owner, (PIN,), "test-register",
                                  entry_digest=sha256(BOOTSTRAP).hexdigest())
        self.access = Access(registered, project, lambda: self.clock)
        self.tools = inventory()
        self.compute = inventory()
        self.policy = POLICIES[queue]
        self.storage = Storage(True, True, True, True, True, True, True, GIB)
        self.current = None
        self.versions = {}
        self.available = GIB
        self.writable = self.allowed_node = True
        self.active = []
        self.grants = OPERATIONS
        self.private_store = None

    def connect(self, **changes):
        peer = Handshake(self.site, self.owner, (PIN,), True, False, self.clock + 600,
                         "pbs", True, (ENTRY,), self.grants, self.storage)
        self.channel = Channel(replace(peer, **changes))
        view = self.access.connect(self.channel)
        view.update(queues={name: p.state for name, p in POLICIES.items()},
                    software=sorted(self.tools), node_status="pending")
        return view

    def operation(self, action, request):
        return Operation(self.site, self.owner, self.project, ENTRY, action, request,
                         self.channel.peer.expires)

    def authorize(self, action, request):
        if self.access.view()["state"] != "connected":
            raise PermissionError("Connect to the registered site")
        receipt = self.access.authorize(self.operation(action, request))
        if action in ("submit", "create"):
            if not self.current or self.current["missing"]:
                raise PermissionError("Complete the PBS environment preview")
            if self.discover(self.current["mode"])["environment"] != self.current["environment"]:
                raise PermissionError("PBS environment changed")
            if self.policy != self.reviewed or self.policy.queue != self.queue:
                raise PermissionError("Queue policy changed")
        return receipt

    def discover(self, mode, *, compute=False):
        tools = catalog(self.compute if compute else self.tools)
        tools.extend(self.active)
        return discover(mode, tools, versions=VERSIONS, checked=self.clock,
                        scope=[self.site, self.owner, self.queue, "x86_64", "v5", self.project])

    def preview(self, mode="quick", batches=3, cores=4, memory_gb=12, maxcore=2048, walltime="01:00:00"):
        self.current = None
        self.authorize("check", "preview")
        plan = preview(self.policy, batches=batches, cores=cores, memory_gb=memory_gb,
                       maxcore=maxcore, walltime=walltime)
        self.reviewed = self.policy
        self.current = self.discover(mode)
        self.current.update(plan)
        return deepcopy(self.current)

    def node(self, job_id, **changes):
        # In this profile the check runs inside a confirmed allocation, never
        # as a side effect of a metadata query.
        self.authorize("submit", "node")
        allocation = dict(job_id=job_id, queue=self.queue, approved=True,
                          nodes=["node1"] * self.current["cores"], shared=True, executable=True,
                          cpu_compatible=True, work_free=GIB, scratch_free=GIB,
                          work_required=1024, scratch_required=1024,
                          limits=dict(available_bytes=32 * GIB, affinity_cores=8))
        allocation.update(changes)
        return verify_node(self.policy, self.current, self.current, self.discover(self.current["mode"],
                           compute=True), job_id=job_id, allocation=allocation)

    def prepare(self, mode, *, confirmation=None, transfer=False, license_confirmed=False,
                mirror=True, packages=None, payloads=None):
        self.authorize("prepare", "runtime")
        if transfer is True:
            self.authorize("transfer", "package-import")
        plan = installation(self.discover(mode), packages or {}, versions=VERSIONS,
                            private=self.channel.peer.storage.private,
                            mirror=mirror, transfer=transfer, license_confirmed=license_confirmed)
        if confirmation is not None:
            if self.channel.peer.storage.available < plan["peak_bytes"]:
                raise PermissionError("Insufficient private quota")
            installed = install(plan, packages or {}, payloads or {}, self, confirmation=confirmation)
            self.active.extend(packages[name].tool for name in installed)
        return plan

    def stage_version(self, destination, contents):
        if destination in self.versions:
            if self.versions[destination] != contents:
                raise PermissionError("Cannot replace a runtime")
            return []
        if self.private_store:
            self.private_store.stage_version(destination, contents)
        self.versions[destination] = contents
        return list(contents)

    def logout(self):
        return self.access.disconnect()


class PrivateStore:
    """A disposable, owner-only mirror of the installation area. No execution."""
    def __init__(self):
        self.temp = TemporaryDirectory(prefix="confonmr-sim-private-")
        self.root = Path(self.temp.name).resolve()
        self.folder = self.root / "private" / "runtime"
        self.folder.mkdir(parents=True, mode=0o700)

    def stage_version(self, destination, contents):
        final = self.root / destination
        if (final.parent != self.folder or len(final.name) != 64
                or not all(char in "0123456789abcdef" for char in final.name)
                or self.folder.resolve(strict=True) != self.folder or final.exists()
                or not contents.keys() <= VERSIONS.keys()):
            raise ValueError("Invalid private stage")
        with TemporaryDirectory(dir=self.folder) as stage:
            staged = Path(stage) / "verified"
            staged.mkdir(mode=0o700)
            for name, data in contents.items():
                with (staged / name).open("xb") as stream:
                    stream.write(data)
                if (staged / name).read_bytes() != data:
                    raise ValueError("Private artifact was not staged")
            staged.rename(final)
