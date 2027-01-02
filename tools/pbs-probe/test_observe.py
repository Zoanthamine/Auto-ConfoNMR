"""No live processes are inspected. The mock tree contains an unrelated job."""
from contextlib import contextmanager, redirect_stdout
import io
import json
import unittest
from unittest.mock import patch

import observe


JOB = b"44444.private-server"
GROUP = b"0::/pbs/private-job"
USER = 77777
STATUS = (b"Uid:\t77777 77777 77777 77777\nCpus_allowed_list:\t0-3,9\n"
          b"voluntary_ctxt_switches: 4\nnonvoluntary_ctxt_switches: 13\n")


def stat(name, parent, born=11111, ticks=22):
    return (f"123 ({name}) S {parent} " + "0 " * 9 + f"{ticks} 0 0 0 0 0 1 0 {born} 0").encode()


def process(pid, name, ppid, children=b""):
    return {"stat": stat(name, ppid), "status": STATUS, "environ": [JOB], "cgroup": GROUP,
            f"task/{pid}/stat": stat(name, ppid), f"task/{pid}/status": STATUS,
            f"task/{pid}/schedstat": b"1000 1234 1", f"task/{pid}/children": children}


class ObserveTests(unittest.TestCase):
    def setUp(self):
        self.identity = (USER, GROUP, JOB)
        self.table = {12341: process(12341, "private)name", 2, b"12342"),
                      12342: process(12342, "xtb", 12341),
                      12343: process(12343, "other", 2)}
        self.seen, self.opens = {}, []

        @contextmanager
        def fake(pid):
            self.opens.append(pid)
            if pid not in self.table:
                raise FileNotFoundError
            def read(key):
                if key not in self.table[pid]:
                    raise FileNotFoundError
                return self.table[pid][key]
            yield read, lambda: [int(key.split("/")[1]) for key in self.table[pid]
                                 if key.startswith("task/") and key.endswith("/stat")]
        self.enter_patch(patch.object(observe, "_process", fake))
        self.enter_patch(patch.object(observe.os, "getpid", return_value=54321))

    def enter_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def tree(self, prev=None):
        return observe._tree(12341, self.identity, self.seen, prev or {}, 100)

    def test_process_and_thread_deltas(self):
        with patch.object(observe.time, "monotonic", side_effect=[1., 1., 3., 3.]):
            rows, prev = self.tree()
            self.assertIsNone(rows[1]["cpu_pct"])
            self.table[12342].update({"stat": stat("xtb", 12341, ticks=422),
                                     "task/12342/schedstat": b"9 300001234 3",
                                     "task/12342/status": STATUS.replace(b": 13", b": 16")})
            rows, _ = self.tree(prev)
        self.assertEqual(self.opens, [12341, 12342] * 2)
        self.assertEqual(rows[1]["affinity_cpus"], 5)
        self.assertEqual(rows[1]["cpu_pct"], 200)
        self.assertEqual(rows[1]["involuntary_switches"], 3)
        self.assertEqual(rows[1]["runqueue_wait_s"], 0.3)

    def test_fail_closed(self):
        for key, value in (("status", STATUS.replace(b"77777", b"44444")),
                           ("cgroup", b"0::/other"), ("environ", [b"44445.private-server"]),
                           ("environ", []), ("stat", stat("xtb", 12343))):
            with self.subTest(key=key), patch.dict(self.table[12342], {key: value}):
                with self.assertRaises(PermissionError):
                    self.tree()
        with patch.object(observe, "_process", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.tree()

    def test_pid_reuse(self):
        self.tree()
        self.table[12341]["stat"] = stat("private)name", 2, born=11112)
        with self.assertRaises(PermissionError):
            self.tree()

    def test_missing_child(self):
        del self.table[12342]
        del self.table[12341]["task/12341/schedstat"]
        rows, _ = self.tree()
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["runqueue_wait_s"])

    def test_unavailable_children_interface(self):
        del self.table[12341]["task/12341/children"]
        with self.assertRaises(PermissionError):
            self.tree()

    def test_pinned_threads(self):
        self.table[12342].update({"task/12344/stat": stat("xtb", 12341),
                                  "task/12344/status": STATUS.replace(b"0-3,9", b"2,7"),
                                  "task/12344/children": b""})
        rows, _ = self.tree()
        self.assertEqual(rows[1]["thread_affinity_union"], 6)
        self.assertEqual(rows[1]["thread_affinity_min"], 2)

    def test_anonymous_json(self):
        node = dict(pbs_hosts=1, pbs_matches_node=True)
        out = io.StringIO()
        with patch.object(observe, "_job", return_value=self.identity), \
                patch.object(observe.time, "time", return_value=1000.), \
                patch.object(observe.nodeinfo, "snapshot", return_value=node), \
                patch.object(observe.os, "sysconf", return_value=100, create=True), redirect_stdout(out):
            observe.observe(12341, 10., 1)
            node["pbs_matches_node"] = False
            with self.assertRaises(PermissionError):
                observe.observe(12341, 10., 1)
        data = json.loads(out.getvalue())
        self.assertEqual([r["kind"] for r in data["processes"]], ["other", "xtb"])
        self.assertNotRegex(out.getvalue(), r"private|pid|77777|1234[12]|/pbs|44444")


if __name__ == "__main__":
    unittest.main()
