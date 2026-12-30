"""Check one staged V5 report against its sources before publishing any sample."""
from collections import defaultdict
from contextlib import closing
import csv
import json
import math
from pathlib import Path
from zipfile import BadZipFile

import module_options
import orca7
from coupling_methods import BALLY_FACTOR
from science_formats import orca_ecd_read, xyz_text
from science_runtime import digest, require


def _read(path):
    return json.loads(path.read_bytes())


def _rows(path, required):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        require(header and all(header) and len(set(header)) == len(header)
                and set(required.split()) <= set(header), f"Invalid columns: {path.name}")
        for values in reader:
            yield dict(zip(header, values, strict=True))


def _index(rows, keys):
    result = {}
    for row in rows:
        key = tuple(row[k] for k in keys.split())
        require(all(key) and key not in result, f"Empty or duplicate key: {key}")
        result[key] = row
    return result


def _number(value):
    require(not isinstance(value, bool) and math.isfinite(float(value)), f"Nonfinite value: {value}")
    return float(value)


def _check(row, reference, label):
    for column, expected in reference.items():
        actual = row[column]
        if type(expected) in (int, float):
            ok = abs(_number(actual) - expected) < 1e-8
        else:
            ok = actual == expected or (actual in ("", None) and expected in ("", None))
        require(ok, f"Invalid {column} in {label}")


def _verify(path, keys, expected):
    actual = _index(_rows(path, keys), keys)
    require(actual.keys() == expected.keys(), f"Unexpected row set: {path.name}")
    for key, row in actual.items():
        _check(row, expected[key], (path.name, key))


def _conformers(root, output, candidates, top_n):
    summary = _read(root / "summary.json")
    require(set(summary) == set(candidates), "Incomplete conformer summaries")
    states = {}
    for cid in candidates:
        folder = root / cid
        manifest = output / cid / "conformers.json"
        state = states[cid] = _read(manifest)
        records = sorted(state["records"], key=lambda r: (-r["weight"], r["id"]))
        require(records and state["candidate"] == cid and all(_number(r["weight"]) >= 0 for r in records)
                and abs(math.fsum(r["weight"] for r in records)-1) < 1e-8, f"Invalid populations: {cid}")
        selected = records[:top_n]
        ids = [r["id"] for r in selected]
        coverage = sum(r["weight"] for r in selected)
        model = ("electronic_energy_hartree" if state.get("weight_model") == "gfn2_electronic_energy"
                 else "gibbs_hartree")
        local = _read(folder / "summary.json")
        require(summary[cid] == dict(local, manifest_sha256=digest(manifest)), f"Summary mismatch: {cid}")
        _check(local, dict(candidate=cid, ids=ids, ensemble_size=len(records), weight_model=model,
                           exported=len(ids), selected_coverage=coverage, requested_top_n=top_n), cid)
        low = min(r[model] for r in records)
        expected, frames = {}, []
        for r in records:
            name, weight = r["id"], r["weight"]
            exported = name in ids
            expected[name,] = dict(weight_model=model, relative_energy_kcal_mol=(r[model]-low)*627.509474,
                                   full_ensemble_percent=100*weight, exported=str(exported),
                                   selected_normalized_percent=100*weight/coverage if exported else None,
                                   selected_coverage_percent=100*coverage,
                                   property_weight_percent=100*r["nmr_weight"] if name in state.get("nmr_ids", ()) else None)
            if exported:
                geom = r["geometry"]
                require(geom and all(len(a) == 4 and all(math.isfinite(x) for x in a[1:]) for a in geom),
                        f"Invalid geometry: {cid}/{name}")
                comment = f"{name}; population={weight:.12f}; selected_share={weight/coverage:.12f}; model={model}"
                frame = xyz_text(geom, comment)
                require((folder / f"{name}.xyz").read_text(encoding="utf-8") == frame, f"Invalid XYZ: {cid}/{name}")
                frames.append(frame)
        require(len(records) == len(expected), f"Duplicate conformer: {cid}")
        _verify(folder / "populations.csv", "conformer", expected)
        require((folder / "top_conformers.xyz").read_text(encoding="utf-8") == "".join(frames),
                f"Invalid XYZ ensemble: {cid}")
    return states


def _pair_inputs(folder, kind):
    inputs = folder.parent / ("_inputs_" + folder.name)
    keys = module_options.EVIDENCE_FILES[kind]
    prefix = "model_" if (inputs / f"model_{keys[0]}.csv").is_file() else ""
    return {key: inputs / f"{prefix}{key}.csv" for key in keys}


def _j_comparison(folder, states, fc):
    """Aggregate signed pairs first, then take magnitudes only when requested."""
    from coupling import _error_metrics, pair_key

    files = _pair_inputs(folder, "j")
    mapping = _index(_rows(files["j_assignments"], "candidate signal atoms_a atoms_b"), "candidate signal")
    expected, main = {}, {}
    for peak in _rows(files["j_experiment"], "signal mode j_hz"):
        signal, mode, obs = peak["signal"], peak["mode"], _number(peak["j_hz"])
        main[signal,] = dict(Mode=mode, Experimental_Hz=obs)
        for cid in states:
            assignment = mapping[cid, signal]
            left, right = (list(map(int, assignment[k].split(";"))) for k in ("atoms_a", "atoms_b"))
            values = [fc[cid, pair_key(a, b)] for a in left for b in right]
            raw = sum(values) / len(values)
            hz = BALLY_FACTOR*raw
            if mode == "magnitude":
                hz = abs(hz)
            expected[cid, signal] = dict(mode=mode, bond_count=int(peak.get("bond_count") or 3),
                                         experimental_hz=obs, fc_raw_hz=raw, bally_j_hz=hz, error_hz=hz-obs)
            main[signal,][cid+"_Bally_Hz"] = hz
    root = folder / "module_exports/coupling"
    _verify(root / "J_comparison_bally.csv", "candidate signal", expected)
    metrics = {}
    for cid in states:
        errors = [row["error_hz"] for key, row in expected.items() if key[0] == cid]
        values = _error_metrics(errors)
        metrics[cid, "bally"] = dict(N_signals=values["n_signals"], MAE_Hz=values["MAE_hz"],
                                     RMSE_Hz=values["RMSE_hz"], MaxErr_Hz=values["MaxErr_hz"],
                                     MeanSignedErr_Hz=values["mean_signed_error_hz"])
    _workbook(root / "coupling_JHH_fast.xlsx",
              {"Main": ("Signal", main), "J_Metrics": ("Candidate Method", metrics)})


def _j_workbook(path, states, fc):
    from coupling import pair_key, worksheet_title
    from openpyxl import load_workbook

    with closing(load_workbook(path, read_only=True)) as book:
        for cid, state in states.items():
            geometry = state["records"][0]["geometry"]
            atoms = [i for i, a in enumerate(geometry, 1) if a[0] == "H"]
            raw = worksheet_title("J_", cid)
            scaled = worksheet_title("Bally参考_", raw[2:])
            for title, first, factor in ((raw, 1, 1.0), (scaled, 9, BALLY_FACTOR)):
                rows = book[title].iter_rows(min_row=first, values_only=True)
                require(next(rows) == ("H atom", *atoms), f"Invalid J matrix header: {title}")
                for atom, (label, *values) in zip(atoms, rows, strict=True):
                    require(atom == label, f"Invalid J row: {title}/{atom}")
                    for other, value in zip(atoms, values, strict=True):
                        if atom == other:
                            require(value is None, f"Invalid J diagonal: {title}")
                        else:
                            expected = factor * fc[cid, pair_key(atom, other)]
                            require(type(value) in (int, float) and abs(value-expected) < 1e-8,
                                    f"Invalid J value: {title}/{atom}/{other}")


def _properties(folder, cfg, states, modules, counts):
    """Read existing receipts and logs. Never run an engine to repair missing data."""
    raw, averaged, raw_j = {}, {}, {}
    fc = defaultdict(float)
    for cid, state in states.items():
        for r in state["records"]:
            conf = r["id"]
            if conf not in state.get("nmr_ids", ()):
                continue
            weight = r["nmr_weight"]
            if modules["coupling"]:
                pairs = orca7.read(r["coupling"]["coupling"], cfg, "JHH_fast", r["geometry"])["fc_hz"]
                for pair, value in pairs.items():
                    raw_j[cid, conf, *pair.split(",")] = dict(fc_hz=value, weight=weight)
                    fc[cid, pair] += weight*value
            if modules["base"] != "nmr":
                continue
            for method in cfg["methods"]:
                log = Path(r["nmr"][method])
                source = digest(log)
                for atom, (element, value) in orca7.read(log, cfg, method, r["geometry"])["shielding"].items():
                    raw[cid, method, conf, str(atom)] = dict(element=element, shielding_ppm=value,
                                                            weight=weight, source_sha256=source)
                    entry = averaged.setdefault((cid, method, str(atom)), dict(element=element, shielding_ppm=0.0))
                    entry["shielding_ppm"] += weight*value
    if modules["coupling"]:
        coupling = folder / "module_exports/coupling"
        info = _read(coupling / "comparison_status.json")
        require(raw_j and info["status"], "Incomplete coupling report")
        _verify(coupling / "per_conformer_J.csv", "candidate conformer atom_a atom_b", raw_j)
        _verify(coupling / "weighted_JHH_fast.csv", "candidate pair",
                {k: dict(weighted_fc_hz=v, JHH_fast_hz=v*BALLY_FACTOR) for k, v in fc.items()})
        _j_workbook(coupling / "coupling_JHH_fast.xlsx", states, dict(fc))
        if info["experiment_status"] == "paired_experiment":
            _j_comparison(folder, states, dict(fc))
        counts["j_pairs"] = len(fc)
    if modules["base"] == "nmr":
        require(raw, "No shieldings")
        _verify(folder / "per_conformer_shielding.csv", "candidate method conformer atom", raw)
        _verify(folder / "weighted_shielding.csv", "candidate method atom", averaged)
        counts["shieldings"] = len(raw)
    return averaged


def _spectra(root, cfg, averages, fits, counts):
    settings = module_options.analysis(cfg)
    methods = module_options.spectrum_methods(settings["spectrum_method"], cfg["methods"])
    protocol = _read(root / "spectrum_protocol.json")
    models = orca7.parameters(cfg)["dp4"]
    expected = {}
    for (cid, method, atom), row in averages.items():
        element, sigma = row["element"], row["shielding_ppm"]
        if method not in methods or element not in ("H", "C"):
            continue
        fit = fits.get(method, {}).get(cid, {}).get(element, {})
        if "slope" in fit:
            delta = fit["slope"]*sigma + fit["intercept"]
        else:
            fit = models[method]["linear_fit"][element]
            delta = (models[method]["TMS"][element]-sigma-fit["intercept"])/fit["slope_delta_u_vs_exp"]
        nucleus = "1H" if element == "H" else "13C"
        expected[cid, method, nucleus, atom] = delta
    traces = _index(protocol["traces"], "candidate method nucleus")
    require(traces and traces.keys() == {k[:3] for k in expected}, "Spectrum trace set mismatch")
    for (cid, method, nucleus), row in traces.items():
        name = f"{cid}_{method}_{nucleus}_simulated.svg"
        require(row["image"] == name and (root / name).stat().st_size, f"Missing trace: {name}")
    lines = set()
    counts["computed_peaks"] = len(expected)
    for row in _rows(root / "spectrum_peaks.csv", "candidate method nucleus atom delta_ppm source note"):
        trace = row["candidate"], row["method"], row["nucleus"]
        ppm = _number(row["delta_ppm"])
        source = row["source"]
        if source == "computed":
            key = (*trace, row["atom"])
            require(key in expected and abs(ppm-expected.pop(key)) < 0.00005001, f"Incorrect shift: {key}")
        elif source == "computed_line":
            require(trace in traces and not row["atom"], f"Unexpected spectrum line: {trace}")
            lines.add(trace)
        else:
            category = {"experimental_line": "experimental", "anmr_peak": "external_anmr"}[source]
            require(not any((row["candidate"], row["method"], row["atom"]))
                    and row["nucleus"] in {item["nucleus"] for item in protocol[category]}, "Unexpected external peak")
    require(not expected and lines == traces.keys(), "Incomplete spectrum peaks")
    counts["traces"] = len(traces)
    counts["strong_coupling"] = sum(r["kind"] == "strong_coupling_possible" for r in protocol["warnings"])


def _workbook(path, expected):
    from openpyxl import load_workbook
    with closing(load_workbook(path, read_only=True)) as book:
        for sheet, (keys, reference) in expected.items():
            rows = iter(book[sheet].values)
            header = next(rows)
            require(all(header) and len(set(header)) == len(header), f"Invalid worksheet: {sheet}")
            actual = _index((dict(zip(header, row, strict=True)) for row in rows), keys)
            require(actual.keys() == reference.keys(), f"Incomplete worksheet: {sheet}")
            for key, row in actual.items():
                for column, value in reference[key].items():
                    if type(value) in (int, float):
                        require(type(row[column]) in (int, float), f"Expected numeric {column}: {key}")
                _check(row, reference[key], key)


def _comparison_scope(folder, cfg, output, result):
    """Bind the scored data to this sample, including unlisted ranking metrics."""
    inputs = folder.parent / ("_inputs_" + folder.name)
    checked = _read(inputs / "data_check.json")
    automatic = checked["shift_status"] == "auto_sorted_unassigned"
    assignments = folder / "auto_assignments.csv" if automatic else inputs / "assignments.csv"
    mode = "auto_sorted_unassigned" if automatic else "explicit_assignments"
    require(checked["shift_status"] in ("paired_experiment", "auto_sorted_unassigned")
            and result["assignment_mode"] == mode
            and result["experiment_sha256"] == digest(inputs / "experiment.csv")
            and result["assignments_sha256"] == digest(assignments), "Mismatched comparison inputs")
    candidates = [entry["id"] for entry in cfg["candidates"]]
    sources = _index(result["provenance"], "candidate")
    require(checked["candidates"] == candidates and set(sources) == {(cid,) for cid in candidates}
            and all(sources[cid,]["manifest_sha256"] == digest(Path(output) / cid / "conformers.json")
                    for cid in candidates), "Mismatched comparison candidates")
    branches = {branch["kind"] + "_" + branch["method"]: branch["kind"] for branch in cfg["postprocessing"]}
    require(result["methods"] == cfg["methods"] and set(result["descriptive_fits"]) == set(cfg["methods"])
            and isinstance(result["statistics"], dict)
            and result["statistics"].keys() == branches.keys(), "Mismatched comparison methods")

    for name, kind in branches.items():
        entry = result["statistics"][name]
        require(isinstance(entry, dict) and "probabilities" not in entry and "probabilities_percent" not in entry,
                "Unexpected legacy ranking: " + name)
        scores = entry.get("result", {})
        require(isinstance(scores, dict), "Invalid scores: " + name)
        if entry["status"] == "single_candidate_absolute_only":
            require(kind == "sts" and len(candidates) == 1 and set(scores) == set(candidates)
                    and "Prel_percent" not in scores[candidates[0]], "Unexpected single-candidate ranking")
            continue
        if entry["status"] != "exploratory_custom_protocol":
            require(not scores, "Scores for an unassessed branch: " + name)
            continue
        eligible = {n for n, state in entry["nuclei"].items() if state["status"] == "scoreable"}
        require(eligible and eligible <= {"C", "H"}, "Missing scoreable nucleus: " + name)
        if kind == "sts":
            require(eligible == {"C"}, "Unexpected STS nuclei")
            tables = {"Prel_percent": {cid: row["Prel_percent"] for cid, row in scores.items()}}
        else:
            tables = scores["probabilities_percent"]
            expected = {"combined", *eligible}
            if kind == "dp4plus":
                expected = {n + suffix for n in eligible for suffix in ("_scaled", "_unscaled", "_combined")}
                expected.add("all_combined")
            require(isinstance(tables, dict) and set(tables) == expected, "Invalid ranking metrics: " + name)
        for metric, table in tables.items():
            require(len(candidates) >= 2 and isinstance(table, dict) and set(table) == set(candidates)
                    and all(type(value) in (int, float) and 0 <= value <= 100 for value in table.values())
                    and abs(math.fsum(table.values()) - 100) < 1e-8,
                    f"Invalid candidate probabilities: {name}/{metric}")


def _comparison(folder, cfg, states, averages, result, counts):
    """Use method inputs, assignments, raw shielding and scores as independent witnesses."""
    keys = "method candidate signal"
    mapping = _index(_rows(folder / "assignment_snapshot.csv", keys+" atoms nucleus"), keys)
    artifacts = _read(folder / "reproducibility_manifest.json")["comparison_artifact_sha256"]
    require(artifacts["comparison_results.json"] == digest(folder / "comparison_results.json"),
            "Changed comparison results")
    source = folder.parent / ("_inputs_" + folder.name)
    peaks = list(_rows(source / "experiment.csv", "signal nucleus ppm"))
    if "model_numbering.json" in artifacts or (folder / "model_numbering.json").is_file():
        for name in ("model_numbering.json", "model_experiment.csv", "model_assignments.csv"):
            require(artifacts[name] == digest(folder / name), f"Model snapshot changed: {name}")
        numbering = _read(folder / "model_numbering.json")
        names = numbering["source_signals"]
        peaks = [dict(p, signal=names.get(p["signal"], p["signal"])) for p in peaks]
        _verify(folder / "model_experiment.csv", "signal", _index(peaks, "signal"))
        # Per-method CH2 ranks can differ. Only the primary method defines this file.
        assignments = _index(_rows(folder / "model_assignments.csv", "candidate signal atoms"), "candidate signal")
        for (method, cid, signal), entry in mapping.items():
            if method == numbering["method"]:
                require(assignments[cid, signal]["atoms"] == entry["atoms"], "Model assignment changed")
    excluded = set(result["exchangeable_protons"]["excluded_signals"])
    active = _index((p for p in peaks if p["signal"] not in excluded), "signal")
    summary, signals = {}, {}
    for method in cfg["methods"]:
        stats = result["statistics"]
        dp = stats.get("dp4plus_"+method, {})
        sts = stats.get("sts_"+method, {})
        scores = dp.get("result", {})
        p = scores.get("probabilities_percent", {})
        model = orca7.parameters(cfg)["dp4"][method]
        inputs = _index(_rows(folder / f"method{method}_comparison_input.csv", "signal nucleus experimental_ppm"), "signal")
        require(inputs and inputs.keys() == active.keys() and set(result["descriptive_fits"][method]) == set(states),
                f"Incomplete comparison: {method}")
        for key, peak in active.items():
            _check(inputs[key], dict(nucleus=peak["nucleus"], experimental_ppm=_number(peak["ppm"])), key)
        for cid in states:
            info = sts.get("result", {}).get(cid, {})
            summary[method, cid] = dict(
                solvent=cfg["solvent"], DP4_status=dp.get("status"),
                DP4_C_pct=p.get("C_combined", {}).get(cid), DP4_H_pct=p.get("H_combined", {}).get(cid),
                DP4_CH_pct=p.get("all_combined", {}).get(cid), STS_status=sts.get("status", "solvent_not_calibrated"),
                STS_Pmean=info.get("Pmean"), STS_Prel_pct=info.get("Prel_percent"),
                STS_MAE=info.get("MAE"), STS_RMSD=info.get("RMSE"))
            fits = scores.get("details", {}).get(cid, {}).get("fits", {})
            residuals = {r["signal"]: r for r in info.get("calibrated_residuals", ())}
            for (signal,), row in inputs.items():
                key = method, cid, signal
                assignment = mapping[key]
                nucleus = row["nucleus"]
                atoms = [averages[cid, method, str(int(a))] for a in assignment["atoms"].split(";")]
                require(nucleus == assignment["nucleus"] and all(a["element"] == nucleus for a in atoms),
                        f"Assignment mismatch: {key}")
                sigma = sum(a["shielding_ppm"] for a in atoms)/len(atoms)
                _check(row, {cid: sigma}, key)
                obs = _number(row["experimental_ppm"])
                tms = model["TMS"][nucleus]
                scaling = model["linear_fit"][nucleus]
                delta = (tms-sigma-scaling["intercept"])/scaling["slope_delta_u_vs_exp"]
                fit = fits.get(nucleus)
                fitted = (tms-sigma-fit["intercept"])/fit["slope"] if fit else None
                st = residuals.get(signal, {})
                signals[key] = dict(atoms=assignment["atoms"], nucleus=nucleus, experimental_ppm=obs,
                                    sigma_ppm=sigma, TMS=tms, delta_u=tms-sigma, STX150_ppm=delta,
                                    STX150_error=delta-obs, DP4_scaled=fitted, DP4_error=fitted-obs if fit else None,
                                    STS_ppm=st.get("fitted_ppm"), STS_error=st.get("residual_ppm"),
                                    STS_p=st.get("p_two_sided"))
        def subset(rows):
            return {k: v for k, v in rows.items() if k[0] == method}

        profile = orca7.SHIELD[method]
        names = [profile["dp4plus_profile"], profile["sts_profile"], "tms_6solv.json", "v5_registry.json"]
        heavy = profile.get("sts_heavy_profile")
        if heavy and (orca7.ROOT / heavy).is_file():
            names.append(heavy)
        sources = {(name,): dict(method=method, solvent=cfg["solvent"], sha256=digest(orca7.ROOT / name))
                   for name in names}
        _workbook(folder / f"{method}_comparison.xlsx",
                  {"候选比较": ("method candidate", subset(summary)), "逐信号": (keys, subset(signals)),
                   "标定来源": ("profile", sources)})
    require(signals.keys() == mapping.keys(), "Unexpected assignment set")
    _verify(folder / "v5_candidates.csv", "method candidate", summary)
    _verify(folder / "v5_signals.csv", keys, signals)
    counts["signals"] = len(signals)


def _noe(root, cfg, output, states, counts):
    from noe import _contacts, _compare
    info = _read(root / "noe_summary.json")
    if info["status"] == "rdkit_unavailable":
        return
    from isomer_align import load_candidate_mol
    require(set(info["weight_model"]) == set(states), "NOE candidate mismatch")
    total = 0
    mols = {}
    for candidate in cfg["candidates"]:
        cid = candidate["id"]
        if cid in info["unavailable_candidates"]:
            continue
        frames = states[cid]["records"]
        mol = load_candidate_mol(output, cid, frames[0]["geometry"], candidate["input"], cfg.get("charge", 0))
        mols[cid] = mol
        expected = {}
        for contact in _contacts(mol, frames).values():
            if contact["r_eff_angstrom"] <= 5.0:
                key = tuple(";".join(map(str, contact[k])) for k in ("atoms_a", "atoms_b"))
                expected[key] = {k: contact[k] for k in ("pair", "r_eff_angstrom", "r_min_angstrom",
                                                         "r_max_angstrom", "r_stddev_angstrom", "mean_r6")}
        _verify(root / f"noe_distances_{cid}.csv", "atoms_a atoms_b", expected)
        total += len(expected)
    if info["status"] == "comparison_complete":
        frames = {cid: states[cid]["records"] for cid in mols}
        evidence = dict(files=_pair_inputs(root.parent.parent, "noe"))
        rows, metrics = _compare(mols, frames, evidence)
        require(metrics == info["comparison"], "NOE comparison metrics mismatch")
        for row in rows:
            row["is_reference"] = str(row["is_reference"])
        _verify(root / "noe_comparison.csv", "candidate signal", _index(rows, "candidate signal"))
    counts["noe_pairs"] = total


def _ecd(root, cfg, states, counts):
    info = _read(root / "metadata.json")
    require(set(info["coverage"]) == set(states), "ECD candidate mismatch")
    settings = module_options.analysis(cfg)
    curves = centers = inside = 0
    for cid, state in states.items():
        selected = {r["id"]: r for r in state["records"] if r["id"] in state["nmr_ids"]}
        for method in module_options.options(cfg)["ecd_methods"]:
            folder = root / cid / ("method"+method)
            expected = {}
            for conf, r in selected.items():
                for t in orca_ecd_read(Path(r["ecd"][method]))["transitions"]:
                    expected[conf, str(t["state"])] = dict(t, weight=r["nmr_weight"])
                    centers += 1
                    inside += settings["ecd_min_nm"] <= t["wavelength_nm"] <= settings["ecd_max_nm"]
            _verify(folder / "transitions.csv", "conformer state", expected)
            # validate_curves independently rebuilds the grid and every ordinate.
            curves += 1
    counts.update(ecd_curves=curves, ecd_transitions=centers, ecd_in_window=inside)


def validate_report(folder, cfg, output, *, paired=False):
    """Return checked counts. A failed check blocks the entire pending publication."""
    import diagnostic_report
    from report_curves import validate_curves
    from report_evidence import check_rendered_sample

    folder = Path(folder)
    root = folder / "module_exports"
    modules = module_options.options(cfg)
    counts = {}
    try:
        check_rendered_sample(folder, paired)
        candidates = [c["id"] for c in cfg["candidates"]]
        states = _conformers(root / "conformers", Path(output), candidates, module_options.analysis(cfg)["top_n"])
        counts["conformers"] = sum(len(state["records"]) for state in states.values())
        averages = _properties(folder, cfg, states, modules, counts)
        result = {}
        if paired:
            result = _read(folder / "comparison_results.json")
            _comparison_scope(folder, cfg, output, result)
            _comparison(folder, cfg, states, averages, result, counts)
        elif modules["base"] == "nmr":
            require(_read(folder / "comparison_status.json")["status"] == "raw_exports_complete_assignment_required"
                    and not any((folder / name).exists() for name in ("comparison_results.json", "v5_candidates.csv",
                                                                    "v5_signals.csv")), "Unexpected NMR ranking")
        if modules["spectra"]:
            _spectra(root / "spectra", cfg, averages, result.get("descriptive_fits", {}), counts)
        if modules["noe"]:
            _noe(root / "noe", cfg, output, states, counts)
        if modules["ecd"]:
            _ecd(root / "ecd", cfg, states, counts)
        # Reconstruct descriptive fits and CH2 display labels from the method inputs.
        shifts = diagnostic_report.collect(folder)["model_shift_rows"]
        model = folder / "model_shift_results.csv"
        if shifts or model.exists():
            keys = "method candidate signal"
            _verify(model, keys, _index(shifts, keys))
        validate_curves(folder, cfg, output, states)
    except (OSError, ArithmeticError, LookupError, TypeError, ValueError, csv.Error, BadZipFile, StopIteration) as exc:
        raise ValueError(f"Invalid report {folder.name}: {exc}") from exc
    return counts
