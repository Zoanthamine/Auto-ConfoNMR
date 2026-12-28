"""T31. Exercise the fixed receiver and the real local freeze without WSL or chemistry."""
from copy import deepcopy
from unittest.mock import patch
from uuid import uuid4

import wsl_entry as entry
import wsl_protocol as wire
from test_freeze_local import LocalCase
from test_plan_budget import LIMITS, REQUEST


TARGET = wire.Target("Ubuntu", "tester", 1000, "/env/python", "/app/wsl_entry.py", "offline")
COST = dict(work=200, scratch=300, output=400)


class ReceiverTests(LocalCase):
    def setUp(self):
        super().setUp()
        self.site["scratch_root"] = str(self.root)
        self.identity = self.enterContext(patch.object(entry, "_identity"))
        self.load = self.enterContext(patch("personal_site.load_site", return_value=self.site))
        self.private = self.enterContext(patch("ledger_store._private"))
        self.disk = self.enterContext(patch.object(entry, "_on_distro_disk", return_value=True))
        self.volume = self.enterContext(patch("managed_resources._volume", return_value=("dev:1", 500)))
        self.limits = self.enterContext(patch("managed_resources._limits", return_value=LIMITS))
        self.body = dict(storage=COST, data=wire.packet(self.files), limits=LIMITS, request=REQUEST)

    def transmit(self, action, body, *, error=None, modify=None):
        msg = wire.request(TARGET, action, deepcopy(body), uuid4().hex)
        if modify:
            modify(msg)
        result = wire.decode(entry.respond(wire.encode(msg)))
        self.assertEqual([result[k] for k in ("id", "action", "version")], [msg["id"], msg["action"], 1])
        if error:
            self.assertEqual(result["error"], error)
            self.assertNotIn("result", result)
        else:
            self.assertNotIn("error", result)
            return result["result"]

    def freeze(self, plan, **kwargs):
        return dict(self.body, project="case1", plan_id=plan["plan_id"], accept_changes=True,
                    accept_concurrency=False) | kwargs

    def test_real_p05_and_same_name(self):
        hello = self.transmit("hello", {})
        self.assertEqual(hello["target"]["uid"], 1000)
        self.transmit("probe", dict(storage=COST))
        self.probe.assert_not_called()
        result = self.transmit("preview", self.body)
        plan = result["plan"]
        self.assertEqual(plan["input_sha256"], self.body["data"]["sha256"])
        self.assertFalse((self.root / "case1").exists())
        body = self.freeze(plan)
        receipt = self.transmit("create", body)["receipt"]
        self.assertEqual(receipt["plan_id"], plan["plan_id"])
        self.assertEqual(receipt["backend"], "local")
        project = self.root / "case1"
        for name, text in self.files.items():
            if name != "studio_export.json":
                self.assertEqual((project / name).read_bytes(), text.encode())
        self.assertFalse(any(p.name in {"run_nmr.pbs", "submit.sh", "cluster.json"}
                             for p in project.rglob("*")))
        self.transmit("create", body, error="project_exists")
        self.assertGreaterEqual(self.identity.call_count, 5)

    def test_stale_confirmation_never_publishes(self):
        plan = self.transmit("preview", self.body)["plan"]
        body = self.freeze(plan, plan_id="f" * 64)
        self.transmit("create", body, error="plan_rejected")
        self.assertFalse((self.root / "case1").exists())

    def test_protocol_rejects_jobs_commands_and_path_overrides(self):
        for change in (lambda m: m.update(action="run"), lambda m: m["body"].update(env={}),
                       lambda m: m.update(shell="sh"), lambda m: m["body"].update(site="/other"),
                       lambda m: m["body"].update(project="../outside"),
                       lambda m: m["body"].update(accept_changes="yes")):
            self.transmit("preview", self.body, error="invalid_request", modify=change)
        self.transmit("preview", self.body, error="incompatible", modify=lambda m: m.update(version=0))
        self.probe.assert_not_called()
        self.load.assert_not_called()

    def test_corruption_precedes_probes(self):
        self.transmit("preview", self.body, error="invalid_input",
                      modify=lambda m: m["body"]["data"]["sha256"].clear())
        self.load.assert_not_called()
        self.probe.assert_not_called()

    def test_identity_and_site_fail_closed(self):
        self.identity.side_effect = wire.ChannelError("wrong_target")
        self.transmit("preview", self.body, error="wrong_target")
        self.load.assert_not_called()
        self.identity.side_effect = None
        self.load.side_effect = ValueError("sensitive data")
        self.transmit("preview", self.body, error="site_unavailable")
        self.probe.assert_not_called()

    def test_private_roots_required(self):
        self.private.side_effect = ValueError("not private")
        self.transmit("preview", self.body, error="unsafe_root")
        self.probe.assert_not_called()

    def test_second_unaccounted_virtual_disk_is_unsafe(self):
        self.disk.return_value = False
        self.transmit("preview", self.body, error="unsafe_root")
        self.probe.assert_not_called()

    def test_combined_and_separate_disk_exhaustion(self):
        for volumes in ([("one", 499), ("one", 499)], [("one", 199), ("two", 400)],
                        [("one", 200), ("two", 299)]):
            self.volume.side_effect = volumes
            self.transmit("preview", self.body, error="linux_space")
        self.probe.assert_not_called()

    def test_capacity_is_rechecked_before_creation(self):
        plan = self.transmit("preview", self.body)["plan"]
        self.limits.return_value = dict(LIMITS, affinity_cores=1)
        self.transmit("create", self.freeze(plan), error="resources")
        self.assertFalse((self.root / "case1").exists())

    def test_unchanged_budget_survives_memory_noise(self):
        plan = self.transmit("preview", self.body)["plan"]
        self.limits.return_value = dict(LIMITS, available_bytes=LIMITS["available_bytes"] - 1)
        result = self.transmit("create", self.freeze(plan))
        self.assertEqual(result["receipt"]["plan_id"], plan["plan_id"])
