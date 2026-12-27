"""Unit tests for optional exploratory heavy-atom STS sensitivity analysis."""
from pathlib import Path
import json
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import orca7
import sts_sensitivity as api

PROFILE = orca7.ROOT / "sts_SC_offset.json"
HEAVY = orca7.ROOT / "sts_heavy_exploratory.json"


def _base_rows():
    # Minimal 4-carbon CDCl3 test set (2 candidates, identical mask)
    common = [
        ("C1", "1", "sp3-CH3", 20.0, 165.0, 164.0, ""),
        ("C2", "2", "sp3-CH2/CH/C", 45.0, 140.0, 139.0, ""),
        ("C3", "3", "sp2-CH", 125.0, 62.0, 61.0, ""),
        ("C4", "4", "sp3-CH2/CH/C", 61.0, 113.0, 112.0, "Cl"),
    ]
    rows = []
    for cid, shift in (("cand_a", 0.0), ("cand_b", 2.0)):
        for sig, atom, bk, exp, s_fast, s_acc, tag in common:
            rows.append(
                dict(
                    method="NMR_fast",
                    candidate=cid,
                    signal=sig,
                    STS_source="CDCl3",
                    experimental_ppm=exp,
                    atoms=atom,
                    bucket=bk,
                    sigma_ppm=s_fast + (shift if sig == "C2" else 0.0),
                    tag=tag,
                )
            )
    return rows


def main():
    assert HEAVY.is_file(), f"Missing {HEAVY}"
    params = api.load(PROFILE)
    hx = api.load(HEAVY)

    # 1. Profile integrity: 3 methods x 7 heavy-atom categories, all unique & >=6 compounds
    assert hx["status"] == "exploratory"
    assert hx["base_sha256"] == api.digest(orca7.ROOT / orca7.SHIELD["NMR_fast"]["sts_profile"])
    expected_tags = {"Br_sp3", "Br_sp2", "S_sp2", "S_sp3", "Cl_sp2", "Cl_sp3", "sp3-C-OSO2R_sp3"}
    for m in ("NMR_fast", "NMR_acc", "NMR_ctrl"):
        assert set(hx["methods"][m]) == expected_tags
        for tag, rec in hx["methods"][m].items():
            assert rec["scope"] == "unique"
            assert rec["compounds"] >= 6

    # 2. Missing --heavy must be rejected when heavy substituent is present
    rows = _base_rows()
    try:
        api.score(rows, params, None)
        raise AssertionError("Expected ValueError when heavy profile is missing")
    except ValueError as exc:
        assert "Heavy atom detected" in str(exc)

    # 3. With valid --heavy, Cl_sp3 correction applies and extrapolation flag is recorded when out of range
    cal_cl = hx["methods"]["NMR_fast"]["Cl_sp3"]
    rows_extrap = _base_rows()
    for r in rows_extrap:
        if r["signal"] == "C4":
            r["sigma_ppm"] = cal_cl["sigma_min"] - 10.0
    res, terms = api.score(rows_extrap, params, hx)
    assert len(res) == 8  # 2 candidates x 4 modes
    assert any("Cl_sp3" in r["flags"] for r in res)
    assert any("extrapolation" in r["flags"] for r in res)
    c4_terms = [t for t in terms if t["signal"] == "C4"]
    assert all(float(t["sigma"]) != float(t["raw_sigma"]) for t in c4_terms)

    # 4. Bad base_sha256 must be rejected
    bad_hx = json.loads(json.dumps(hx))
    bad_hx["base_sha256"] = "0" * 64
    try:
        api.score(rows, params, bad_hx)
        raise AssertionError("Expected ValueError for mismatched base_sha256")
    except ValueError as exc:
        assert "Wrong heavy-atom profile" in str(exc)

    # 5. Unsupported element (I / F) must be rejected in site_tag
    geom_f = {
        "bonds": [[1, 2]],
        "conformers": [{"geometry": [["C", 0.0, 0.0, 0.0], ["F", 1.3, 0.0, 0.0]]}],
    }
    try:
        api.site_tag({"atoms": "1"}, geom_f)
        raise AssertionError("Expected ValueError for unsupported element F")
    except ValueError as exc:
        assert "Unsupported atom F" in str(exc)

    from rdkit import Chem
    import postprocess as pp
    for smiles, given, expected in [('CF','None','C-F'), ('C(Cl)Cl','None','multiple'),
                                    ('CCl','C-Br','topology_conflict'), ('CS','None','C-S'),
                                    ('COS(=O)(=O)C','None','C-OSO2R')]:
        row = dict(candidate='x',signal='C1',atoms='1',heavy_atom=given,carbon_type='sp3-CH2/CH/C')
        fixed,_ = pp.reconcile_sts_mapping([row],{'x':Chem.MolFromSmiles(smiles)})
        assert fixed[0]['heavy_atom']==expected
    transferred=[dict(r,STS_transfer=True,cpcm='benzene') for r in rows]
    assert all('new_solvent' in x['flags'] for x in api.score(transferred,params,hx)[0])

    # 6. Integration with orca7.parameters() and postprocess.sts() (V5.0-rc2 main workflow)
    import postprocess as pp
    cfg = {"solvent": "chloroform", "methods": ["NMR_fast", "NMR_acc", "NMR_ctrl"]}
    params_v5 = orca7.parameters(cfg)
    for m in ("NMR_fast", "NMR_acc", "NMR_ctrl"):
        sts_p = params_v5["sts"][m]
        for key in (
            "sp3-CH2/CH/C|C-Cl", "sp2-CH|C-Cl",
            "sp3-CH2/CH/C|C-Br", "sp2-CH|C-Br",
            "sp3-CH2/CH/C|C-S", "sp2-CH|C-S",
            "sp3-CH2/CH/C|C-OSO2R",
        ):
            assert key in sts_p["heavy"], f"Missing {key} for {m}"
        assert "sp3-CH2/CH/C|C-I" not in sts_p["heavy"]

    # Confirm postprocess.sts() matches sts_sensitivity.score(..., hx) for NMR_fast native mode
    data_v5 = {}
    for cid in ("cand_a", "cand_b"):
        subset = [r for r in rows if r["candidate"] == cid]
        data_v5[cid] = [
            dict(
                nucleus="C",
                signal=r["signal"],
                atoms=r["atoms"],
                experimental_ppm=float(r["experimental_ppm"]),
                shielding=float(r["sigma_ppm"]),
                carbon_type=r["bucket"],
                heavy_atom=("C-" + r["tag"]) if r["tag"] else "None",
            )
            for r in subset
        ]
    res_sens, _ = api.score(rows, params, hx)
    sens_map = {r["candidate"]: r["Prel_pct"] for r in res_sens if r["mode"] == "native"}
    res_pp = pp.sts(data_v5, params_v5["sts"]["NMR_fast"])
    for cid, expected in sens_map.items():
        actual = res_pp[cid]["Prel_percent"]
        assert abs(actual - expected) < 1e-9, f"{cid}: {actual} vs {expected}"

    # Unsupported C-I must still be rejected by _sts_predictions
    try:
        pp._sts_predictions([dict(carbon_type="sp3-CH2/CH/C", heavy_atom="C-I", shielding=130.0)], params_v5["sts"]["NMR_fast"])
        raise AssertionError("Expected ValueError for C-I")
    except ValueError as exc:
        assert "Unsupported STS heavy-atom correction" in str(exc)

    print("PASS test_sts_heavy_exploratory: 3x7 profile, Cl_sp3 correction, extrapolation flag, tamper & F/C-I rejection, rc2 sts() parity")


if __name__ == "__main__":
    main()
