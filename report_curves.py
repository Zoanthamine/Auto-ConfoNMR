"""Rebuild exported multiplet positions and ECD curves without invoking an engine."""
from collections import Counter
import json
from pathlib import Path

from project_files import read_table
from module_options import analysis, options, spectrum_methods
from science_formats import orca_ecd_read
from science_runtime import digest, require


def _measurements(inputs, peaks, settings):
    import spectrum

    job = json.loads((inputs / "job_post.json").read_bytes())
    check = json.loads((inputs / "data_check.json").read_bytes())
    pair = check["module_evidence"]["j"]
    unpaired = pair["status"] == "unpaired_for_sample" and options(job)["coupling"]
    expected = Counter()
    if not (unpaired and pair["origin"] in ("sample", "shared")):
        prefix = "model_" if (inputs / "model_j_experiment.csv").is_file() else ""
        files = {k: inputs / (prefix + k + ".csv") for k in pair["files"]}
        for nucleus in ("1H", "13C"):
            data = spectrum.experimental_lines(job, inputs, job["candidates"][0]["id"],
                                               nucleus, evidence={"files": files})
            for center, couplings in data:
                positions, _ = spectrum.multiplet(center, couplings, settings["spectrum_field_mhz"],
                                                   settings["spectrum_j_cutoff_hz"])
                for ppm in positions:
                    expected["experimental_line", nucleus, round(ppm, 4), ""] += 1
    if not unpaired:
        for name in filter(None, analysis(job)["anmr_files"].split(",")):
            path = inputs / name
            trace = spectrum.read_anmr(path)
            found = spectrum.peak_pick(trace, settings["anmr_peak_threshold"], settings["anmr_peak_separation_ppm"])
            for ppm, height in found:
                expected["anmr_peak", spectrum._anmr_nucleus(path.name), round(ppm, 4),
                         f"{path.name}|{height:.3f}"] += 1
    actual = Counter((r["source"], r["nucleus"], float(r["delta_ppm"]), r["note"])
                     for r in peaks if r["source"] in ("experimental_line", "anmr_peak"))
    require(actual == expected, "Measured lines differ from the sample snapshot")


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
    _measurements(inputs, peaks, settings)


def _curves(root, states, methods, settings):
    import numpy as np
    from ecd import experimental, spectrum
    from ecd_compare import evaluate

    folder = root.parent.parent
    inputs = folder.parent / ("_inputs_" + folder.name)
    exp_path = inputs / "ecd_experiment.csv"
    metadata = json.loads((root / "metadata.json").read_bytes())
    original = root / "experiment_original.csv"
    if exp_path.is_file():
        require(original.is_file() and digest(original) == digest(exp_path) == metadata["experimental_sha256"],
                "Changed ECD experiment")
    else:
        require(not original.exists() and metadata["experimental_sha256"] is None, "Unexpected ECD experiment")
    measured = experimental(exp_path)
    step = settings["ecd_step_nm"]
    wavelengths = np.arange(float(settings["ecd_min_nm"]), settings["ecd_max_nm"] + step*.5, step)
    scale, shift = settings["ecd_energy_scale"], settings["ecd_shift_nm"]
    for cid, state in states.items():
        by_method = {}
        for method in methods:
            by_method[method] = []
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
                by_method[method].extend(dict(t, conformer=record["id"], weight=record["nmr_weight"])
                                         for t in transitions)
                args = transitions, wavelengths, settings["ecd_fwhm_ev"], settings["ecd_gauge"]
                curve = spectrum(*args)
                check(record["id"], curve)
                raw += record["nmr_weight"] * curve
                adjusted = curve if (scale, shift) == (1, 0) else spectrum(*args, scale, shift)
                displayed += record["nmr_weight"] * adjusted
            check("raw_delta_epsilon", raw)
            check("display_delta_epsilon", displayed)
        summary, tables, *_ = evaluate(cid, by_method, measured, settings)
        require(summary == metadata["comparison"][cid], "ECD summary mismatch")
        for name, rows in tables.items():
            path = root / cid / f"ecd_{name}.csv"
            if rows:
                expected = [{k: "" if v is None else str(v) for k, v in r.items()} for r in rows]
                require(path.is_file() and read_table(path, tuple(rows[0])) == expected,
                        "Invalid ECD comparison: " + name)
            else:
                require(not path.exists(), "Unexpected ECD comparison: " + name)


def validate_curves(folder, cfg, output, states):
    modules, settings = options(cfg), analysis(cfg)
    if modules["spectra"]:
        _lines(folder, cfg, output, settings)
    if modules["ecd"]:
        _curves(folder / "module_exports/ecd", states, modules["ecd_methods"], settings)
