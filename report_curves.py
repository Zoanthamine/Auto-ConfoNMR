"""Rebuild exported multiplet positions and ECD curves without invoking an engine."""
from collections import Counter
import json
from pathlib import Path

from experiment_batch import read_table
from module_options import analysis, options, spectrum_methods
from nmrflow import orca_ecd_read, require


def _lines(folder, cfg, output, settings):
    import spectrum

    # The original assignments, including equivalent groups, drove this
    # sample's spectrum. Never borrow a fit or assignment from another report.
    inputs = folder.parent / ("_inputs_" + folder.name)
    result = folder / "comparison_results.json"
    fits = json.loads(result.read_bytes())["descriptive_fits"] if result.is_file() else {}
    matrices = spectrum.weighted_coupling(cfg, output)
    expected = Counter()
    for method in spectrum_methods(settings["spectrum_method"], cfg["methods"]):
        deltas, _, _ = spectrum._delta_table(cfg, output, method, fits=fits)
        for cid, atoms in deltas.items():
            for element, delta in atoms.values():
                if element == "C":
                    expected[cid, method, "13C", round(delta, 4)] += 1
            groups = spectrum.assigned_proton_groups({"assignments": "assignments.csv"}, inputs, cid)
            builders, _ = spectrum.proton_builders(atoms, matrices.get(cid, {}), groups)
            for center, couplings in builders:
                positions, _ = spectrum.multiplet(center, couplings, settings["spectrum_field_mhz"],
                                                   settings["spectrum_j_cutoff_hz"])
                for ppm in positions:
                    expected[cid, method, "1H", round(ppm, 4)] += 1
    peaks = read_table(folder / "module_exports/spectra/spectrum_peaks.csv",
                       ("candidate", "method", "nucleus", "atom", "delta_ppm", "source", "note"))
    actual = Counter((r["candidate"], r["method"], r["nucleus"], float(r["delta_ppm"]))
                     for r in peaks if r["source"] == "computed_line")
    require(actual == expected, "Computed spectrum lines differ from the selected ensemble")


def _curves(root, states, methods, settings):
    import numpy as np
    from ecd import spectrum

    step = settings["ecd_step_nm"]
    wavelengths = np.arange(float(settings["ecd_min_nm"]), settings["ecd_max_nm"] + step*.5, step)
    scale, shift = settings["ecd_energy_scale"], settings["ecd_shift_nm"]
    for cid, state in states.items():
        for method in methods:
            columns = ("wavelength_nm", "raw_delta_epsilon", "display_delta_epsilon", *state["nmr_ids"])
            rows = read_table(root / cid / ("method" + method) / "curves.csv", columns)
            require(len(rows) == len(wavelengths), "Incomplete ECD grid")

            def check(column, expected):
                actual = np.asarray([row[column] for row in rows], dtype=float)
                require(np.all(np.abs(actual - expected) < 1e-8), f"Invalid ECD curve: {cid}/{method}/{column}")

            check("wavelength_nm", wavelengths)
            raw = np.zeros_like(wavelengths)
            displayed = np.zeros_like(wavelengths)
            for record in state["records"]:
                if record["id"] not in state["nmr_ids"]:
                    continue
                transitions = orca_ecd_read(Path(record["ecd"][method]))["transitions"]
                args = transitions, wavelengths, settings["ecd_fwhm_ev"], settings["ecd_gauge"]
                curve = spectrum(*args)
                check(record["id"], curve)
                raw += record["nmr_weight"] * curve
                adjusted = curve if (scale, shift) == (1, 0) else spectrum(*args, scale, shift)
                displayed += record["nmr_weight"] * adjusted
            check("raw_delta_epsilon", raw)
            check("display_delta_epsilon", displayed)


def validate_curves(folder, cfg, output, states):
    modules, settings = options(cfg), analysis(cfg)
    if modules["spectra"]:
        _lines(folder, cfg, output, settings)
    if modules["ecd"]:
        _curves(folder / "module_exports/ecd", states, modules["ecd_methods"], settings)
