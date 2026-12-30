"""Candidate admission fails closed, including when discovery silently loses a case."""
from copy import deepcopy
from pathlib import Path
import hashlib
import tempfile
import unittest

import candidate_gate as gate
import layer_guard as layers


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.options = dict(commit="a"*40, archive="b"*64, scope=sorted(gate.SCOPE), real=False, allowed_sites=[])
        self.results = {p:dict(platform=p, commit="a"*40, archive="b"*64, contracts=sorted(gate.REQUIRED),
                                 architecture=True, approved_for_release=False, differences=0, samples=1,
                                 templates_changed=[], **{k:"d"*64 for k in
                                 ("image", "snapshot", "transport", "report", "science", "compute")})
                        for p in gate.PLATFORMS}

    def test_missing_contract_or_lost_platform(self):
        self.assertTrue(gate.validate(self.results, **self.options))
        for platform in self.results:
            for case in gate.REQUIRED:
                subset = deepcopy(self.results)
                subset[platform]["contracts"].remove(case)
                with self.assertRaisesRegex(ValueError, "contract coverage"):
                    gate.validate(subset, **self.options)
            with self.assertRaises(ValueError):
                gate.validate({platform:self.results[platform]}, **self.options)

    def test_mismatched_science_or_wrong_scope(self):
        for key, value in (("real", True), ("allowed_sites", ["anything"]), ("scope", ["public"])):
            with self.assertRaises(ValueError):
                gate.validate(self.results, **{**self.options,key:value})
        for field, value in (("image",""), ("snapshot","c"*64), ("differences",1), ("samples",0),
                             ("samples", True), ("differences", 0.0), ("templates_changed", None),
                             ("templates_changed", ""), ("image","0"*64),
                             ("approved_for_release",True), ("architecture",False),
                             ("templates_changed",["different"]), ("commit","0"*40), ("compute","a"*64)):
            result = deepcopy(self.results)
            result["ubuntu"][field] = value
            with self.assertRaises(ValueError):
                gate.validate(result, **self.options)

    def test_coverage_requires_exact_runner_and_success(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        steps = {}
        for key, cls in gate.CASES.values():
            log = "".join(f"{name} ({label}.{name}) ... ok\n"
                          for name, (group, label) in gate.CASES.items() if key == group)
            (root / (key + ".log")).write_bytes(log.encode())
            steps[key] = dict(ok=True, rc=0, log_sha256=hashlib.sha256(log.encode()).hexdigest())
        self.assertEqual(gate.contracts(root, steps), gate.REQUIRED)
        file = root/"integration-all.log"
        first, rest = file.read_bytes().split(b"\n", 1)
        for content in (rest, first.replace(b" ... ok", b" ... skipped\nok") + b"\n" + rest,
                        first.replace(b"PBSContracts", b"Other") + b"\n" + rest):
            file.write_bytes(content)
            steps["integration-all"]["log_sha256"] = hashlib.sha256(content).hexdigest()
            with self.assertRaises(ValueError):
                gate.contracts(root, steps)

    def test_legacy_exceptions_cannot_reappear_or_core_change_layer(self):
        registration = {r["module"]:r["layer"] for r in layers.read_csv("modules.csv")}
        roots = set("""postprocess shift_statistics candidate_identity candidate_refinement science_config
                     science_formats sampling_chemistry calibration_profiles coupling annpra_nmr
                     project_options protocol_options ann_pra diagnostic_report report_evidence
                     report_curves report_validation sample_analysis spectrum""".split())
        self.assertTrue(all(registration[k]=="domain" for k in roots))
        self.assertEqual(layers.read_csv("exceptions.csv"), [])
        data = layers.audit(layers.ROOT, completed={"A11"})
        for group in layers.cycles(data.graph(data.imports)):
            self.assertEqual({registration[k] for k in group}, {"adapter"})
