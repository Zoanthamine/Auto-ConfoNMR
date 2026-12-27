"""End-to-end offline tests for V5.0-rc02: optional J input, signal-level J matching, StereoCheck & report."""
import base64
import csv
import json
import sys
import tempfile
from pathlib import Path

from rdkit import Chem

import coupling
import diagnostic_report as dr
import stereo_enum
import stereocheck
import web_studio as ui


def test_j_normalization_and_csv():
    assert stereo_enum.normalize_j_hz("", "H") == ""
    assert stereo_enum.normalize_j_hz(None, "C") == ""
    assert stereo_enum.normalize_j_hz("  9.5   6.6 ", "H") == "9.5 6.6"
    for bad in ("9.5,6.6", "abc", "-1.0", "45.0"):
        try:
            stereo_enum.normalize_j_hz(bad, "H")
            raise AssertionError(f"should reject {bad}")
        except ValueError:
            pass
    try:
        stereo_enum.normalize_j_hz("9.5", "C")
        raise AssertionError("should reject J on C")
    except ValueError:
        pass

    # Backward-compatible 3-column CSV when no j_hz provided
    csv_no_j = stereo_enum.experiment_csv([{"signal": "C1", "nucleus": "C", "ppm": "40.2"},
                                           {"signal": "H1", "nucleus": "H", "ppm": "3.2"}])
    assert csv_no_j.splitlines()[0] == "signal,nucleus,ppm"

    # 4-column CSV when any j_hz provided
    csv_with_j = stereo_enum.experiment_csv([{"signal": "C1", "nucleus": "C", "ppm": "40.2"},
                                             {"signal": "H1", "nucleus": "H", "ppm": "3.2", "j_hz": "9.5  6.6"}])
    assert csv_with_j.splitlines()[0] == "signal,nucleus,ppm,j_hz"
    assert "H1,H,3.2,9.5 6.6" in csv_with_j


def test_studio_j_and_domain_roundtrip():
    rigid_resp = ui.api_inspect(dict(structure="C[C@@H]1CCC[C@H](O)C1"))
    assert rigid_resp["stereocheck_domain"]["in_domain"] is True
    flex_resp = ui.api_inspect(dict(structure="CCCCCCCCCCC(O)CC"))
    assert flex_resp["stereocheck_domain"]["in_domain"] is False
    rigid = ui.api_custom_candidate(dict(name="rigid", structure="C[C@@H]1CCC[C@H](O)C1"))["variant"]

    cand = {k: rigid[k] for k in ("id", "pdb_text", "sdf_text")}
    rows = [
        {"signal": "C1", "nucleus": "C", "ppm": "70.1"},
        {"signal": "H1", "nucleus": "H", "ppm": "3.55", "j_hz": "9.5 4.2"},
    ]
    with tempfile.TemporaryDirectory() as td:
        folder = Path(td) / "export"
        data = dict(candidates=[cand], task_preset="standard_nmr", mode="export",
                    directory=str(folder), solvent="chloroform", experiment_rows=rows)
        ui.api_prepare(data)
        exp_csv = (folder / "experiment.csv").read_text(encoding="utf-8")
        assert "signal,nucleus,ppm,j_hz" in exp_csv
        assert "H1,H,3.55,9.5 4.2" in exp_csv
        archive = ui.api_export_zip(data)["bytes"]
        restored = ui.api_import_export(dict(zip_base64=base64.b64encode(archive).decode()))
        assert restored["manifest"]["experiment"]["rows"][1]["j_hz"] == "9.5 4.2"


def test_coupling_signal_matching():
    mol = Chem.AddHs(Chem.MolFromSmiles("CC(O)CC"))
    atoms = [a.GetSymbol() for a in mol.GetAtoms()]
    h_idxs = [i + 1 for i, sym in enumerate(atoms) if sym == "H"]
    # Identify a CH proton (parent C has 1 H)
    ch_h = next(i for i in h_idxs if mol.GetAtomWithIdx(i - 1).GetNeighbors()[0].GetTotalNumHs(includeNeighbors=True) == 1)
    pairs = {}
    for a in h_idxs:
        for b in h_idxs:
            if a < b:
                # Assign synthetic FC couplings around ~10 Hz and ~6 Hz
                val = 10.5 if (a == ch_h or b == ch_h) and b % 2 == 0 else 6.8
                pairs[f"{a},{b}"] = val
    with tempfile.TemporaryDirectory() as td:
        pending = Path(td)
        cfg = {"candidates": [{"id": "c1", "input": "c1.pdb"}], "charge": 0}
        pdb_path = pending / "c1.pdb"
        Chem.MolToPDBFile(mol, str(pdb_path))
        geoms = {"c1": [(s, 0.0, 0.0, 0.0) for s in atoms]}
        exp_rows = [{"signal": "H1", "nucleus": "H", "ppm": "3.8", "j_hz": "9.6 6.2"}]
        map_rows = [{"candidate": "c1", "signal": "H1", "atoms": str(ch_h)}]
        summary = coupling._compare_signal_j(cfg, pending, pending, pending, exp_rows, map_rows, {"c1": pairs}, geoms)
        assert summary["c1"]["n_signals"] == 1
        assert summary["c1"]["severe_count"] == 0
        out_csv = pending / "J_signal_comparison.csv"
        assert out_csv.is_file()
        parsed = list(csv.DictReader(out_csv.open(encoding="utf-8-sig")))
        assert len(parsed) == 1 and parsed[0]["status"].startswith("正常")

        # Now test severe J conflict (>= 2.5 Hz)
        exp_bad = [{"signal": "H1", "nucleus": "H", "ppm": "3.8", "j_hz": "2.0"}]
        summary_bad = coupling._compare_signal_j(cfg, pending, pending, pending, exp_bad, map_rows, {"c1": pairs}, geoms)
        assert summary_bad["c1"]["severe_count"] == 1


def test_stereocheck_j_linkage_and_report():
    import os
    base = Path(os.getenv('AUTOCONFONMR_DATA', Path(__file__).resolve().parent.parent / 'orca7_nmr_v5'))
    if not (base / 'V5A_fus_20261226').is_dir():
        print('SKIP optional fus replay (set AUTOCONFONMR_DATA to the benchmark root)')
        return
    sig_csv = next(base.glob("V5A_fus_20261226/verified/results/*/fus_revised/v5_signals.csv"))
    sdf = base / "V5A_fus_20261226/normalized/fus_01.sdf"

    # No J: fus_01 is low residual
    r0 = stereocheck.evaluate(sig_csv, sdf, candidate="fus_01")
    assert r0["verdict"] == stereocheck.LOW
    assert r0["j_check"] is None

    # Moderate J (2.1 Hz): warning only, no penalty
    r_mod = stereocheck.evaluate(sig_csv, sdf, candidate="fus_01", j_rows=[{"signal": "H9", "bond_count": 3, "error_hz": "2.1"}])
    assert r_mod["verdict"] == stereocheck.LOW
    assert r_mod["j_check"]["penalty"] == 0.0
    assert any("中度偏差" in w for w in r_mod["warnings"])

    # Severe J (3.0 Hz): penalized and cannot stay low residual
    r_sev = stereocheck.evaluate(sig_csv, sdf, candidate="fus_01", j_rows=[{"signal": "H9", "bond_count": 3, "error_hz": "3.0"}])
    assert r_sev["verdict"] in (stereocheck.MID, stereocheck.HIGH)
    assert r_sev["j_check"]["penalty"] > 0
    assert r_sev["anomaly"] > r0["anomaly"]

    # High J conflict (4.2 Hz): upgraded to HIGH
    r_hi = stereocheck.evaluate(sig_csv, sdf, candidate="fus_01", j_rows=[{"signal": "H9", "bond_count": 3, "error_hz": "4.2"}])
    assert r_hi["verdict"] == stereocheck.HIGH
    assert "JHH_fast 耦合核查" in stereocheck.render(r_hi)

    # Diagnostic report section rendering smoke test
    html_sc = dr._stereocheck_section({"candidates": ["fus_01"], "stereocheck": {"fus_01": dict(r_hi, status="ok")}},
                                      lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;"))
    assert "StereoCheck 单候选复核" in html_sc
    assert "fus_01" in html_sc
    assert "max 4.20 Hz" in html_sc


def test_spectrum_experimental_j_splitting():
    import spectrum
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "experiment.csv").write_text(
            "signal,nucleus,ppm,j_hz\n"
            "C1,C,15.7,\n"
            "H9,H,1.575,7\n"
            "H2,H,3.40,10.5 3.2\n"
            "C15-Me,H,0.89,7\n",
            encoding="utf-8",
        )
        (root / "assignments.csv").write_text(
            "candidate,signal,atoms\n"
            "pre_01,C1,15\n"
            "pre_01,H9,25\n"
            "pre_01,H2,24\n"
            "pre_01,C15-Me,39;40;41\n",
            encoding="utf-8",
        )
        cfg = {"experiment": "experiment.csv", "assignments": "assignments.csv", "candidates": [{"id": "pre_01"}]}
        h_lines = spectrum.experimental_lines(cfg, root, "pre_01", "1H")
        # 1 (H9) + 1 (H2) + 3 (C15-Me) = 5 proton-weighted entries
        assert len(h_lines) == 5, h_lines
        assert h_lines[0] == (1.575, [7.0])
        assert h_lines[1] == (3.4, [10.5, 3.2])
        assert h_lines[2:] == [(0.89, [7.0])] * 3
        c_lines = spectrum.experimental_lines(cfg, root, "pre_01", "13C")
        assert c_lines == [(15.7, [])]


if __name__ == "__main__":
    test_j_normalization_and_csv()
    test_studio_j_and_domain_roundtrip()
    test_coupling_signal_matching()
    test_stereocheck_j_linkage_and_report()
    test_spectrum_experimental_j_splitting()
    print("All V5.0-rc02 J + StereoCheck tests passed!")
