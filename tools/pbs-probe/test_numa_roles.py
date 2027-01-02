"""Replay the same nine placement frames independently for each compute role."""
import unittest
from unittest.mock import patch

import observe
import test_observe as fixture


# CPU IDs differ from the IDs of the two synthetic memory nodes.
L, R = 13, 14
CPU = {L: 2, R: 7}
FRAMES = (
    # CPU node / allowed memory node for the leader and its worker.
    ("baseline",        (L, L), (R, R), (2, 0, 0, None)),
    ("memory only",     (L, R), (R, L), (2, 2, 0, True)),
    ("unchanged",       (L, R), (R, L), (2, 2, 0, False)),
    ("exchange masks",  (R, L), (L, R), (2, 2, 0, True)),
    ("new worker",      (R, L), (L, R), (2, 2, 0, None)),
    ("missing memory",  (R, L), (L, R), (1, 1, 1, None)),
    ("unmapped CPU",    (R, L), (L, R), (1, 1, 1, None)),
    ("conflicting hex", (R, L), (L, R), (1, 1, 1, None)),
    ("recovered",       (R, L), (L, R), (2, 2, 0, None)),
)


def topology(frame):
    files = {"cpu/online": b"2,7", "node/online": b"13-14", "node/has_memory": b"13-14",
             "node/node13/cpulist": b"2", "node/node14/cpulist": b"7"}
    if frame == "unmapped CPU":
        del files["node/node13/cpulist"]  # The leader still has a valid CPU mapping.
    with patch.object(observe.numa_topology, "_read", side_effect=files.__getitem__):
        return observe.numa_topology.Topology().snapshot()


def status(node, memory, frame=None):
    cpu = CPU[node]
    raw = fixture.STATUS.replace(b"0-3,9", str(cpu).encode()) + b"Cpus_allowed:\t%08x\n" % (1 << cpu)
    if frame == "missing memory":
        return raw
    bitmap = 1 << (L if frame == "conflicting hex" else memory)
    return raw + b"Mems_allowed_list:\t%d\nMems_allowed:\t%08x\n" % (memory, bitmap)


class NumaRoleTests(unittest.TestCase):
    def replay(self, role):
        tree = fixture.ObserveTests()
        self.addCleanup(tree.doCleanups)
        tree.setUp()
        # A single two-thread rank gives complete coverage without counting a driver.
        parent = "mpirun" if role == "orca_mpi" else "python"
        command = "orca_scf_mpi" if role == "orca_mpi" else role
        tree.table[12341] = fixture.process(12341, parent, 2, b"12342")
        p = tree.table[12342] = fixture.process(12342, command, 12341)
        p["stat"] = p["task/12342/stat"] = fixture.stat(command, 12341, threads=2)
        p["task/12344/children"] = b""
        p["task/12344/stat"] = fixture.stat(command, 12341)
        if role != "xtb":
            p["cwd"] = "/private/work/first/conformers/c0008/opt1"
        if role == "orca_mpi":
            p["environ"] += b"\0OMPI_COMM_WORLD_RANK=0\0OMPI_COMM_WORLD_SIZE=1"
        previous = None
        for index, (frame, leader, worker, expected) in enumerate(FRAMES, 1):
            with self.subTest(frame=index, change=frame):
                if frame == "new worker":
                    p["task/12344/stat"] = fixture.stat(command, 12341, born=22222)
                p["status"] = p["task/12342/status"] = status(*leader)
                p["task/12344/status"] = status(*worker, frame=frame)
                _, previous = tree.tree(previous, topology(frame))
                self.assertEqual(set(tree.roles), {parent, role})
                self.assertNotIn("numa", tree.roles[parent])
                if role == "orca_mpi":
                    self.assertEqual(tree.roles[role]["rank_coverage"], "complete")
                assessed, disjoint, unknown, changed = expected
                self.assertEqual(tree.roles[role]["numa"], dict(
                    assessed_threads=assessed, disjoint_threads=disjoint,
                    unknown_threads=unknown, changed=changed))
                if frame in ("memory only", "exchange masks"):
                    self.assertFalse(tree.roles[role]["thread_affinity_union_changed"])

    def test_xtb(self):
        self.replay("xtb")

    def test_orca_driver(self):
        self.replay("orca")

    def test_orca_mpi(self):
        self.replay("orca_mpi")
