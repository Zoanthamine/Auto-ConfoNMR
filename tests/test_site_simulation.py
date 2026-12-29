"""The S01 tests exercise a memory-only harness, never a real scheduler."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from site_simulation import PROFILES, examples, open_lab, source_index
from site_observer import observe, Intercepted


class Isolation(unittest.TestCase):
    def test_changed_registry_cannot_authorize_itself(self):
        import site_simulation
        for replacement in ({}, {"qstat": lambda card: list(card.visible_queues)}):
            with patch.dict(site_simulation._TOOLS, {"login": site_simulation._login, **replacement},
                            clear=True), open_lab() as lab:
                result = lab.run(lab.request, PROFILES[0])
                self.assertEqual(result["reason"], "tools")
                self.assertEqual(result["simulation"]["calls"], 0)

    def test_six_pinned_inputs_and_expected_outcomes(self):
        self.assertEqual({p.name: p.expected for p in PROFILES}, {
            "complete": "reuse", "missing-dependency": "add-crest", "missing-orca": "quick-only",
            "no-install": "no-changes", "no-export": "on-site", "different-node": "stop",
        })
        for profile in PROFILES:
            with self.subTest(profile=profile.name), open_lab() as lab:
                run = lab.run(lab.request, profile)
                self.assertEqual(run["status"], "observed")
                self.assertEqual(run["preview"]["login"], "simulation/self")
                self.assertEqual(run["preview"]["queues"], ["sim-cpu", "sim-view"])
                self.assertEqual(run["preview"]["eligible"], ["sim-cpu"])
                self.assertEqual(run["simulation"]["calls"], 2)
                self.assertFalse(any(run["real"].values()))
                self.assertFalse(any(v for k, v in run["simulation"].items() if k != "calls"))
        self.assertEqual({p.card.install for p in PROFILES}, {"personal", "preinstalled", "portable"})
        self.assertNotIn("crest", PROFILES[1].card.software)
        self.assertNotIn("orca", PROFILES[2].card.software)
        self.assertEqual(PROFILES[3].card.install, "preinstalled")
        self.assertEqual(PROFILES[4].card.policy("retrieve"), "disabled")
        self.assertEqual(PROFILES[5].card.node, "mpi-mismatch")

    def test_request_bound_to_one_lifetime_and_profile_version(self):
        with open_lab() as old:
            previous = old.request
        with open_lab() as new:
            for candidate in (previous, replace(new.request, identity=previous.identity),
                              replace(new.request, home=previous.home)):
                self.assertEqual(new.run(candidate, PROFILES[0])["status"], "refused")
            profile = PROFILES[0]
            for altered in (replace(profile, expected="stop"), replace(profile, version=2),
                            replace(profile, card=replace(profile.card, cores=2))):
                self.assertEqual(new.run(new.request, altered)["status"], "refused")
            # Swapping a directory under the same spelling must invalidate the binding.
            new.request.home.rename(new.request.home.with_name("old"))
            new.request.home.mkdir()
            self.assertEqual(new.run(new.request, profile)["reason"], "path")
        self.assertEqual(new.run(new.request, profile)["status"], "refused")

    def test_rejections_before_any_call(self):
        data = examples()
        self.assertGreaterEqual(data["refusals"].keys(),
                                {"endpoint", "identity", "path", "agent", "missing", "substitution"})
        for name, run in data["refusals"].items():
            with self.subTest(name=name):
                self.assertEqual(run["status"], "refused")
                self.assertFalse(any(run["real"].values()))
                self.assertFalse(any(run["simulation"].values()))
        self.assertEqual(data["monitor-off"]["status"], "untested")
        self.assertIsNone(data["monitor-off"]["real"])
        self.assertEqual(data["calibration"]["simulation"],
                         dict(calls=5, accepted=1, cancelled=1, processes=1, bytes=4,
                              qsub=1, orca=0, uploads=1, installs=0))
        self.assertFalse(any(data["calibration"]["real"].values()))

    def test_no_implicit_zero_for_incomplete_measurement(self):
        with observe() as monitor:
            del monitor.real["orca"]
        self.assertEqual(monitor.report()["status"], "untested")
        with observe() as monitor:
            del monitor.simulation["accepted"]
        self.assertIsNone(monitor.report()["simulation"])
        with patch("site_observer.sys.audit", return_value=None), open_lab() as lab:
            sample = lab.run(lab.request, PROFILES[0])
            self.assertEqual(sample["status"], "untested")
            self.assertIsNone(sample.get("preview"))
        audit = sys.audit
        def drop_call(event, *args):
            if event != "site.stub.call":
                audit(event, *args)
        with patch("site_observer.sys.audit", new=drop_call), open_lab() as lab:
            sample = lab.run(lab.request, PROFILES[0])
            self.assertEqual(sample, dict(status="untested", real=None, simulation=None))

    def test_blocked_events_are_counted_even_if_the_caller_catches_the_error(self):
        # Inject audit events only. Neither process creation nor network I/O is attempted.
        for event, label in (("socket.connect", "connections"), ("subprocess.Popen", "qsub"),
                             ("os.system", "orca"), ("open", "files"), ("sqlite3.connect", "files")):
            with self.subTest(event=event), observe() as monitor:
                with self.assertRaises(Intercepted):
                    sys.audit(event, label)
            self.assertEqual(monitor.report()["status"], "failed")
            self.assertEqual(monitor.report()["real"][label], 1)

    def test_historical_ids_are_namespaced_by_source_and_revision(self):
        values = source_index()
        self.assertEqual(len(values), 188)
        self.assertEqual(values["phase8/66ceb493/probes/B04"], "MISSING")
        self.assertEqual(values["phase8/66ceb493/oracle/control/bare/F"], "TERMINAL")
        self.assertEqual(values["phase8/66ceb493/bash/C01"], "exit=0 extra_qsub=2 retry=1 append=1")
        parent = Path(__file__).parent.lstat()
        with (patch.object(Path, "lstat", return_value=parent),
              patch.object(Path, "read_bytes") as reader,
              self.assertRaises(ValueError)):
            source_index()
        reader.assert_not_called()
        with patch.object(Path, "read_bytes", return_value=b"replaced"), self.assertRaises(ValueError):
            source_index()
