import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import dp5_single
import postprocess
import spectrum


def test_dp5_saturation_clamping_and_total_nan_degradation(monkeypatch, tmp_path):
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    (upstream / "DP5.py").write_text("# mock", encoding="utf-8")

    monkeypatch.setattr(dp5_single, "require", lambda cond, msg="": None if cond else (_ for _ in ()).throw(ValueError(msg)))
    monkeypatch.setattr(dp5_single, "RESOURCES", ())

    class FakeDP5Data:
        def __init__(self, u, n):
            self.Cexp = None
            self.ConfCshifts = None
            self.AtomReps = None
            self.ScaledAtomProbs = None
            self.DP5scaledprobs = [0.01117]
            self.BScaledAtomProbs = [[0.9, 1.0]]

    class FakeCompound:
        def __init__(self, xyz):
            self.representation = [np.zeros(4), np.zeros(4), np.zeros(4)]

        def generate_fchl_representation(self, max_size, cut_distance):
            pass

    monkeypatch.setitem(sys.modules, "qml", SimpleNamespace(Compound=FakeCompound))

    def make_fake_dp5(raw_probs, total_val):
        def kde_probs(isomers, model, bw):
            model.ScaledAtomProbs = raw_probs
            return model

        def boltzmann(isomers, model):
            assert all(0.0 <= v <= 1.0 for row in model.ScaledAtomProbs for v in row)
            return model

        def calc(model):
            return model

        def rescale(model, ns):
            model.DP5scaledprobs = [total_val]
            model.BScaledAtomProbs = [[0.8, 1.0]]
            return model

        return SimpleNamespace(
            DP5data=FakeDP5Data,
            c_distance=6.0,
            kde_probs=kde_probs,
            BoltzmannWeight_DP5=boltzmann,
            Calculate_DP5=calc,
            Rescale_DP5=rescale,
        )

    data = {
        "schema_version": 1,
        "method": "02",
        "candidate": "hex_02",
        "shielding_table_sha256": "s",
        "assignment_sha256": "a",
        "signals": [
            {"signal": "C1", "atom": 1, "experimental_ppm": 50.0},
            {"signal": "C2", "atom": 2, "experimental_ppm": 60.0},
        ],
        "conformers": [{"weight": 1.0, "geometry": [["C", 0, 0, 0], ["C", 1, 0, 0]], "shieldings": [140.0, 130.0]}],
    }

    fake_mod1 = make_fake_dp5([[0.85, 1.0002]], 0.01117278)
    monkeypatch.setattr(importlib.util, "spec_from_file_location", lambda name, path: SimpleNamespace(loader=SimpleNamespace(exec_module=lambda m: None)))
    monkeypatch.setattr(importlib.util, "module_from_spec", lambda spec: fake_mod1)
    out1 = dp5_single.score(data, upstream, {"commit": "b6cf559", "files": {}})
    assert out1["calibration_status"] == "degraded_saturated"
    assert out1["saturated_sites"] == ["C2"]
    assert out1["dp5_score"] == pytest.approx(0.01117278)

    fake_mod2 = make_fake_dp5([[0.85, 1.0]], float("nan"))
    monkeypatch.setattr(importlib.util, "module_from_spec", lambda spec: fake_mod2)
    out2 = dp5_single.score(data, upstream, {"commit": "b6cf559", "files": {}})
    assert out2["calibration_status"] == "degraded_saturated_total_nan"
    assert out2["dp5_score"] == 0.0


def test_spectrum_trace_graceful_budget_coarsening():
    with pytest.raises(Exception, match="Spectrum exceeds the rendering budget"):
        spectrum.lorentzian([0.0] * 10001, [(1.0, 1.0)] * 10000, 0.01)

    builders = [(1.0 + i * 0.05, [1.1, 2.3, 3.7, 4.1, 5.3, 6.7, 7.9, 8.3, 9.7, 11.3, 12.7, 13.9]) for i in range(20)]
    grid, vals, low, high, lines = spectrum._trace(builders, 500.0, 0.5, 0.5, "1H")
    assert len(lines) > 10000
    assert len(grid) * len(lines) <= 100000000
    assert len(vals) == len(grid)


def test_evaluate_absolute_quality_detects_paired_swap():
    cfg = {"postprocessing": [{"kind": "sts", "method": "03"}]}
    assembled = {"03": {"epo_01": [{"signal": "C1", "nucleus": "C"}]}}
    statistics = {
        "sts_03": {
            "result": {
                "epo_01": {
                    "Prel_percent": 100.0,
                    "calibrated_residuals": [
                        {"signal": "C1", "residual_ppm": -0.2},
                        {"signal": "C12", "residual_ppm": -9.25},
                        {"signal": "C13", "residual_ppm": 7.54},
                    ],
                }
            }
        }
    }
    out = postprocess.evaluate_absolute_quality(cfg, assembled, statistics, {})
    br = out["branches"]["sts_03"]
    assert br["red_line_triggered"] is True
    assert len(br["suspected_swaps"]) == 1
    assert br["suspected_swaps"][0]["signals"] == ["C12", "C13"]
    assert any("疑似归属/映射互换" in w for w in out["warnings"])
