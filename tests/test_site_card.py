"""B25 synthetic brief. No SSH session or connection to the user's configuration."""
from dataclasses import asdict, replace
import unittest

from site_card import ACTIONS, SiteCard
from site_briefs import first_site


class SiteContract(unittest.TestCase):
    def test_reviewed_single_node_limits(self):
        site = first_site()
        self.assertEqual(asdict(SiteCard(**asdict(site))), asdict(site))
        self.assertEqual((site.entry, site.auth, site.fingerprint_source),
                         ("lab.invalid", "ephemeral", "test-register"))
        self.assertEqual((site.billing, site.cores, site.memory_gib, site.minutes,
                          site.jobs_per_hour, site.shared), ("test-budget", 8, 32, 60, 2, True))
        self.assertEqual(site.software, ("python", "crest", "xtb", "orca"))
        self.assertEqual(site.node, "matching")
        self.assertEqual(site.scheduler, "pbs-sim-v1")

    def test_unknown_is_retained_and_cannot_enable_actions(self):
        site = first_site()
        for field in ("entry", "auth", "fingerprint_source"):
            pending = replace(site, **{field: None})
            self.assertEqual(pending.prototype("connect"), "pending")
            self.assertNotEqual(pending.prototype("query"), "read-only")
        for field in ("scheduler", "visible_queues", "jobs_per_hour", "shared"):
            pending = replace(site, **{field: None})
            self.assertIsNone(getattr(pending, field))
            self.assertFalse(pending.allocatable("sim-cpu"))

    def test_closed_schema_unknown_version_and_unreviewed_values(self):
        site = first_site()
        for field, value in (
            ("version", True), ("version", 2), ("entry", "external.invalid"),
            ("environment", "live"), ("auth", "password"), ("cores", True),
            ("minutes", 0), ("jobs_per_hour", -1), ("shared", 1),
            ("billing", "other"), ("visible_queues", ("sim-cpu", "sim-cpu")),
            ("software", ("python;exec",)), ("install", "unlimited"),
            ("grants", ("connect", "shell")), ("account", "other"),
            ("command", "shell"), ("private_key", "not-a-key")
        ):
            with self.subTest(field=field), self.assertRaises((ValueError, TypeError)):
                replace(site, **{field: value})

    def test_visible_queue_is_not_allocation_or_grant(self):
        site = first_site()
        self.assertEqual(site.visible_queues, ("sim-cpu", "sim-view"))
        self.assertTrue(site.allocatable("sim-cpu"))
        self.assertFalse(site.allocatable("sim-view"))
        self.assertFalse(site.allocatable("unknown"))
        self.assertFalse(replace(site, usable_queues=None).allocatable("sim-cpu"))
        self.assertFalse(replace(site, shared=False).allocatable("sim-cpu"))
        self.assertEqual(site.prototype("submit"), "disabled")

    def test_nine_grants_are_separate_and_never_expand_the_prototype(self):
        site = first_site()
        self.assertEqual(ACTIONS, ("connect", "query", "upload", "create", "probe",
                                   "submit", "cancel", "report", "retrieve"))
        for action in ACTIONS:
            denied = replace(site, grants=tuple(key for key in ACTIONS if key != action))
            self.assertEqual(denied.policy(action), "disabled")
            self.assertEqual(denied.prototype(action), "disabled")
        self.assertEqual(replace(site, grants=("query",)).prototype("query"), "disabled")
        self.assertEqual(replace(site, grants=("connect",)).prototype("query"), "disabled")
        self.assertEqual(replace(site, grants=None).prototype("connect"), "pending")
        self.assertEqual(replace(site, grants=()).prototype("export"), "local-only")
        self.assertEqual(site.prototype("install"), "disabled")
        for install in ("personal", "preinstalled", "portable"):
            preview = replace(site, install=install, grants=ACTIONS)
            allowed = [a for a in ACTIONS if preview.prototype(a) == "read-only"]
            self.assertEqual(allowed, ["connect", "query"])
        self.assertEqual(replace(site, egress="none", grants=ACTIONS).policy("retrieve"), "disabled")
        self.assertEqual(replace(site, egress=None, grants=ACTIONS).policy("retrieve"), "pending")
        self.assertEqual(site.prototype("shell"), "disabled")
