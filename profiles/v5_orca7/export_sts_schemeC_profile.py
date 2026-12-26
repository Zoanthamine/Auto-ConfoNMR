#!/usr/bin/env python3
"""Export AutoConfoNMR V5.0 STS 2020 Scheme C (cross-solvent shared slope for sparse buckets)
profiles with signed out-of-fold Normal and Student-t error distributions.

Reads strictly from:
  - paper_si_calibration/tables/Table_S4_STS2020_10Bucket_Params.csv
  - paper_si_calibration/tables/Table_S5_STS2020_Signals.csv
  - sts2020_v2_profiles.json (for _GLOBAL lines and metadata provenance)
Writes strictly to:
  - sts2020_schemeC_profiles.json
"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import numpy as np
from scipy.stats import t as student_t

HERE = Path(__file__).resolve().parent
import os
SI_TABLES = Path(os.environ.get("AUTOCONFONMR_SI_TABLES", HERE / "tables"))
S4_PATH = SI_TABLES / "Table_S4_STS2020_10Bucket_Params.csv"
S5_PATH = SI_TABLES / "Table_S5_STS2020_Signals.csv"
V2_PATH = HERE / "sts2020_v2_profiles.json"
OUT_PATH = HERE / "sts2020_schemeC_profiles.json"

METHODS = [
    ("NMR_fast", "M3"),
    ("NMR_acc", "M4"),
    ("NMR_ctrl", "M2"),
]
SOLVENTS = ["CDCl3", "DMSO", "CD3OD"]
BUCKETS = [
    "sp3-CH3",
    "sp3-CH2/CH/C",
    "sp2-CH2",
    "sp2-CH",
    "sp2-C",
    "C=O",
    "X-C=O",
    "COOH",
    "sp-CH",
    "sp-C",
]


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def fit_dist(errs: list[float], pool_label: str) -> dict:
    arr = np.asarray(errs, dtype=float)
    n = int(len(arr))
    mean = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1)) if n > 1 else 0.0
    # Finite-variance Student-t MLE with df bounded to [2.05, 200.0]
    df, loc, scale = student_t.fit(arr)
    if df < 2.05 or df > 200.0:
        df_clamped = float(min(max(df, 2.05), 200.0))
        _, loc, scale = student_t.fit(arr, fdf=df_clamped)
        df = df_clamped
    return {
        "source_pool": pool_label,
        "n_oof": n,
        "normal_mean_ppm": round(mean, 6),
        "normal_sd_ppm": round(sd, 6),
        "student_t_df": round(float(df), 4),
        "student_t_loc_ppm": round(float(loc), 6),
        "student_t_scale_ppm": round(float(scale), 6),
    }


def main() -> None:
    v2 = json.loads(V2_PATH.read_text(encoding="utf-8"))

    # Load S4 clean Scheme C rows
    s4_buckets: dict[tuple[str, str, str], dict] = {}
    s4_summary: dict[tuple[str, str], dict] = {}
    with S4_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row["scope"] != "clean" or row["strategy"] != "C":
                continue
            m = row["method"]
            if m not in {x[0] for x in METHODS}:
                continue
            solv = row["solvent"]
            bk = row["bucket"]
            if bk == "ALL":
                s4_summary[(m, solv)] = row
            else:
                s4_buckets[(m, solv, bk)] = row

    # Load S5 clean Scheme C OOF residuals
    oof_solv: dict[tuple[str, str], list[float]] = {(m, s): [] for m, _ in METHODS for s in SOLVENTS}
    oof_bucket: dict[tuple[str, str, str], list[float]] = {}
    with S5_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row["clean"] != "1":
                continue
            solv = row["solvent"]
            bk = row["bucket"]
            for m, _leg in METHODS:
                col = f"{m}_clean_C_residual_ppm"
                val = float(row[col])
                oof_solv[(m, solv)].append(val)
                oof_bucket.setdefault((m, solv, bk), []).append(val)

    methods_out: dict[str, dict] = {}
    for m, leg in METHODS:
        all_row = s4_summary[(m, "ALL")]
        m_entry: dict = {
            "legacy_id": leg,
            "summary_clean_3solv": {
                "n": int(all_row["n"]),
                "molecules": int(all_row["molecules"]),
                "train_mae_ppm": round(float(all_row["train_MAE_ppm"]), 4),
                "train_rmsd_ppm": round(float(all_row["train_RMSD_ppm"]), 4),
                "loocv_mae_ppm": round(float(all_row["LOOCV_MAE_ppm"]), 4),
                "loocv_rmsd_ppm": round(float(all_row["LOOCV_RMSD_ppm"]), 4),
                "max_abs_oof_ppm": round(float(all_row["max_abs_OOF_ppm"]), 4),
                "bootstrap_A_minus_C_95ci_ppm": [
                    round(float(all_row["A_minus_C_low95_ppm"]), 4),
                    round(float(all_row["A_minus_C_high95_ppm"]), 4),
                ],
                "bootstrap_B_minus_C_95ci_ppm": [
                    round(float(all_row["B_minus_C_low95_ppm"]), 4),
                    round(float(all_row["B_minus_C_high95_ppm"]), 4),
                ],
            },
            "solvents": {},
        }
        for solv in SOLVENTS:
            sr = s4_summary[(m, solv)]
            solv_pool_dist = fit_dist(oof_solv[(m, solv)], f"{m}:{solv}:ALL")
            global_line = (
                v2.get("profiles", {})
                .get("clean", {})
                .get(leg, {})
                .get("sts", {})
                .get(solv, {})
                .get("_GLOBAL", {})
            )
            buckets_out: dict[str, dict] = {}
            if global_line:
                buckets_out["_GLOBAL"] = global_line
            for bk in BUCKETS:
                br = s4_buckets[(m, solv, bk)]
                n = int(br["n"])
                mols = int(br["molecules"])
                errs = oof_bucket.get((m, solv, bk), [])
                dist = fit_dist(errs, f"{m}:{solv}:{bk}") if (n >= 15 and mols >= 6) else dict(solv_pool_dist)
                if n < 15 or mols < 6:
                    dist["bucket_empirical_mean_ppm"] = round(float(np.mean(errs)), 6) if errs else 0.0
                    dist["bucket_empirical_sd_ppm"] = round(float(np.std(errs, ddof=1)), 6) if len(errs) > 1 else 0.0
                buckets_out[bk] = {
                    "n": n,
                    "molecules": mols,
                    "mode": br["mode"],
                    "slope": round(float(br["slope"]), 7),
                    "intercept_ppm": round(float(br["intercept_ppm"]), 6),
                    "train_mae_ppm": round(float(br["train_MAE_ppm"]), 4),
                    "loocv_mae_ppm": round(float(br["LOOCV_MAE_ppm"]), 4),
                    "loocv_rmsd_ppm": round(float(br["LOOCV_RMSD_ppm"]), 4),
                    "max_abs_oof_ppm": round(float(br["max_abs_OOF_ppm"]), 4),
                    "error_dist": dist,
                }
            m_entry["solvents"][solv] = {
                "summary": {
                    "n": int(sr["n"]),
                    "molecules": int(sr["molecules"]),
                    "train_mae_ppm": round(float(sr["train_MAE_ppm"]), 4),
                    "loocv_mae_ppm": round(float(sr["LOOCV_MAE_ppm"]), 4),
                    "loocv_rmsd_ppm": round(float(sr["LOOCV_RMSD_ppm"]), 4),
                    "max_abs_oof_ppm": round(float(sr["max_abs_OOF_ppm"]), 4),
                },
                "solvent_error_pool": solv_pool_dist,
                "buckets": buckets_out,
            }
        methods_out[m] = m_entry

    payload = {
        "schema": "autoconfonmr-v5-sts2020-schemeC/1.0",
        "strategy": "C_cross_solvent_shared_slope",
        "scope": "clean (949 signals across 98 compounds; exclusion_ledger conflicts removed)",
        "fallback_profile": "sts2020_v2_profiles.json (Scheme A)",
        "source": "STS 2020 (10.1021/acs.joc.0c01451) recalibrated natively on ORCA 7.0.0 B97-3c Opt CPCM",
        "formula": "delta_exp = slope * sigma + intercept_ppm",
        "rule": (
            "If bucket has n>=15, molecules>=6, and sigma SD>=4 ppm -> in-solvent OLS; "
            "else pool centered (sigma, delta) across CDCl3/DMSO/CD3OD for the same bucket to estimate a shared slope, "
            "then fit per-solvent intercept delta_bar - slope * sigma_bar."
        ),
        "probability_formula": "P = 2 * t.sf(|err - loc|/scale, df); Pmean = exp(mean(log P)); Prel = softmax(sum(log P))",
        "provenance": {
            "Table_S4_sha256": sha256(S4_PATH),
            "Table_S5_sha256": sha256(S5_PATH),
            "sts2020_v2_profiles_sha256": sha256(V2_PATH),
        },
        "methods": methods_out,
    }
    OUT_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"WROTE {OUT_PATH} ({OUT_PATH.stat().st_size} bytes)")
    for m, _leg in METHODS:
        sm = methods_out[m]["summary_clean_3solv"]
        s_cd = methods_out[m]["solvents"]["CDCl3"]["summary"]["loocv_mae_ppm"]
        s_dm = methods_out[m]["solvents"]["DMSO"]["summary"]["loocv_mae_ppm"]
        s_me = methods_out[m]["solvents"]["CD3OD"]["summary"]["loocv_mae_ppm"]
        print(f"  {m:8s} | 3solv LOOCV MAE={sm['loocv_mae_ppm']:.3f} RMSD={sm['loocv_rmsd_ppm']:.3f} | CDCl3={s_cd:.3f} DMSO={s_dm:.3f} CD3OD={s_me:.3f}")


if __name__ == "__main__":
    main()
