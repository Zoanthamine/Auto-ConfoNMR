"""Trace refinement decisions from raw V5 files without a resumable runner."""
import math
import re

import module_options
import orca7
import polyol
import science_formats as formats
import solvent_options
from sampling_chemistry import filter_rdkit_chemistry, filter_stereochemistry
from science_formats import rms
from science_runtime import digest, require

from candidate_accounting import trace
from candidate_identity import check_json, read_json


def _verify_orca(log, cores):
    text = log.read_text(encoding="utf-8", errors="replace")
    require(re.search(r"Program Version\s+7\.0\.0\b", text)
            and text.count("ORCA TERMINATED NORMALLY") == 1
            and not re.search(r"SCF (?:NOT CONVERGED|DID NOT CONVERGE)|error termination|aborting the run",
                              text, re.I), "Invalid ORCA termination: " + str(log))
    ranks = re.findall(r"Program running with\s+(\d+)\s+parallel MPI-processes", text)
    require((cores == 1 or ranks) and all(int(n) == cores for n in ranks), "ORCA process count changed")
    return text


def _check_geometry(text, geom):
    require(rms(formats._orca_last_cartesian(text), geom) < 1e-4, "ORCA geometry mismatch")


class _Refinement:
    """All paths are derived from the approved job or generated frame IDs."""

    def __init__(self, run, resources, cfg, files):
        self.run = run
        self.resources = resources
        self.cfg = cfg
        self.modules = module_options.options(cfg)
        self.direct = cfg.get("output_layout") == "direct_v1"
        self.remaining = {p for p in files if not p.is_relative_to(run / "sampling")
                          and (p.name.endswith("receipt.json") or
                               (p.suffix == ".log" and p.is_relative_to(run / "conformers")))}
        self.exclusions = []

    def _stage(self, directory, stage, deck):
        stem = formats.artifact_stem(directory, self.cfg, "Orca", stage)
        inp, log = directory / (stem + ".inp"), directory / (stem + ".log")
        path = directory / "receipt.json"
        self.remaining.remove(path)
        self.remaining.remove(log)
        require(inp.read_bytes() == deck.encode(), "Wrong ORCA input: " + stem)
        text = _verify_orca(log, self.cfg["cores"])
        receipt = read_json(path)
        check_json(receipt.pop("input_sha256"), digest(inp), inp)
        check_json(receipt.pop("output_sha256"), digest(log), log)
        return log, receipt, text

    def _geometry(self, directory, geom, template, stage):
        deck = formats.orca_opt_freq_input(self.resources / template, self.cfg, geom)
        log, receipt, text = self._stage(directory, stage, deck)
        xyz = log.with_suffix(".xyz") if stage == "opt" else None
        if xyz:
            check_json(receipt.pop("xyz_sha256"), digest(xyz) if xyz.exists() else None, xyz)
        else:
            _check_geometry(text, geom)
            section = text.rpartition("VIBRATIONAL FREQUENCIES")[2].partition("NORMAL MODES")[0]
            modes = re.findall(r"^\s*(\d+):\s+[-+]?\d+(?:\.\d+)?\s+cm\*\*-1", section, re.M)
            require(list(map(int, modes)) == list(range(3 * len(geom))), "Wrong ORCA mode indices")
        # An ordinary failed process is not a scientific exclusion. Only
        # V5's explicitly receipted rejections may drop an attempted frame.
        try:
            result = formats.orca_read(log, stage, xyz)
            if xyz:
                require(rms(geom, result["geometry"]) < 100, "ORCA optimization geometry changed excessively")
        except ValueError as exc:
            require("ORCA TERMINATED NORMALLY" in log.read_text(errors="replace"), "Unfinished ORCA")
            if stage == "opt":
                check_json(receipt, dict(stage=stage, status="rejected_opt", reason=str(exc)), directory)
            else:
                require("imaginary/zero frequencies" in str(exc), "Unexplained frequency rejection")
                check_json(receipt, dict(stage=stage, status="rejected_frequency"), directory)
            return None, str(exc), xyz
        solvation = self.cfg.get("opt_solvation", "none")
        solvent = self.cfg.get("solvent", "chloroform") if solvation == "cpcm" else None
        check_json(receipt, dict(stage=stage, opt_solvation=solvation, solvent=solvent), directory)
        if xyz:
            _check_geometry(text, result["geometry"])
        return result, str(log), xyz

    def optimize(self, frame, ref, stereo):
        index, comment, geom = frame
        cid = f"c{index:04d}"
        work = self.run / "conformers" / cid
        name = f"Geom_source_{self.run.name}_{cid.upper()}.xyz" if self.direct else "source.xyz"
        require((work / name).read_text(encoding="utf-8") == formats.xyz_text(geom, comment), "Changed source frame")
        for attempt in (1, 2):
            result, reason, xyz = self._geometry(work / f"opt{attempt}", geom,
                                                 f"03_orca_opt_tem{attempt}.inp", "opt")
            if result is None:
                self.exclusions.append(dict(id=cid, attempt=attempt, reason=reason))
                if xyz.exists():
                    try:
                        last = formats.xyz_read(xyz)[-1][1]
                    except ValueError:
                        continue
                    if [a[0] for a in last] == [a[0] for a in geom]:
                        geom = last
                continue
            optimized = result["geometry"]
            try:
                if ref is not None:
                    filter_rdkit_chemistry([("", optimized)], ref)
                elif stereo:
                    filter_stereochemistry([("", optimized)], stereo)
            except ValueError as exc:
                self.exclusions.append(dict(id=cid, attempt=attempt,
                                            reason="Post-opt stereochemistry/connectivity rejected: " + str(exc)))
                break
            return dict(id=cid, geometry=optimized, opt_energy=result["energy"])
        self.exclusions.append(dict(id=cid, reason="All optimization attempts failed or rejected"))
        return None

    def deduplicate(self, rows):
        folder = self.run / "dft_dedup"
        inp, path = folder / "optimized.xyz", folder / "receipt.json"
        self.remaining.remove(path)
        expected = "".join(formats.xyz_text(r["geometry"], str(r["opt_energy"])) for r in rows)
        require(rows and inp.read_text(encoding="utf-8") == expected, "Wrong DFT cluster input")
        receipt = read_json(path)
        directory = receipt.pop("directory")
        require(re.fullmatch("cluster_[A-Za-z0-9_-]+", directory), "Invalid cluster directory")
        output = folder / directory / "cluster.xyz"
        check_json(receipt, dict(input_sha256=digest(inp), output_sha256=digest(output)), path)
        kept, seen = [], set()
        for _, geom in formats.xyz_read(output):
            distance, cid, row = min((rms(geom, r["geometry"]), r["id"], r) for r in rows)
            require(distance < 1e-4 and cid not in seen, "Invalid DFT cluster representative")
            kept.append(row)
            seen.add(cid)
        self.exclusions.extend(dict(id=r["id"], reason="DFT isostat duplicate/threshold exclusion")
                               for r in rows if r["id"] not in seen)
        return kept

    def _single_point(self, row):
        stage = self.run / "conformers" / row["id"] / "sp"
        deck = formats.orca_input(self.cfg, row["geometry"], self.resources / "05_tem.inp")
        log, receipt, text = self._stage(stage, "sp", deck)
        check_json(receipt, dict(solvation=solvent_options.metadata(self.cfg)), stage)
        _check_geometry(text, row["geometry"])
        value, = re.findall(r"FINAL SINGLE POINT ENERGY\s+(" + formats.NUMBER + ")", text)
        energy = float(value)
        require(math.isfinite(energy) and text.count("ORCA TERMINATED NORMALLY") == 1,
                "Invalid single-point result")
        row["sp_energy"] = energy

    def frequencies(self, kept, audit):
        first = self.cfg.get("sp_before_freq", False)
        window = self.cfg.get("sp_freq_window_kcal") if first else None
        if first:
            for row in kept:
                self._single_point(row)
            if window is not None:
                window = float(window)
                kept.sort(key=lambda r: r["sp_energy"])
        attempted, records, excluded, anchor = [], [], [], None
        for row in kept:
            cid = row["id"]
            if anchor is not None:
                delta = (row["sp_energy"] - anchor) * 627.509474
                if delta > window + 1e-12:
                    reason = f"SP energy window exclusion (ΔE_SP = {delta:.2f} kcal/mol > {window:.2f})"
                    excluded.append(dict(id=cid, delta_sp_kcal=delta))
                    self.exclusions.append(dict(excluded[-1], reason=reason))
                    continue
            attempted.append(cid)
            folder = self.run / "conformers" / cid / "freq"
            result, log, _ = self._geometry(folder, row["geometry"], "04_orca_freq_tem.inp", "freq")
            if result is None:
                self.exclusions.append(dict(id=cid, reason=log))
                continue
            row.update(frequency=log, geometry=result["geometry"])
            if not first:
                self._single_point(row)
            if window is not None and anchor is None:
                anchor = row["sp_energy"]
            records.append(row)
        require(records, "No frequency-qualified records")
        if audit:
            audit["sp_frequency_gate"] = dict(window_kcal=window, anchor=records[0]["id"],
                                              anchor_sp_hartree=anchor, sp_count=len(kept),
                                              frequency_attempted=len(kept)-len(excluded),
                                              excluded_before_frequency=excluded)
            check_json(read_json(self.run / "sampling/hbond_selection.json"), audit, "polyol selection")
        return attempted, records

    def populations(self, records):
        settings = self.run / "shermo/settings.ini"
        require(settings.read_text() == formats.shermo_settings(self.cfg, self.resources / "shermo_settings.ini"),
                "Changed Shermo settings")
        for row in records:
            cid = row["id"]
            name = f"Shermo_weight_{self.run.name}_{cid.upper()}" if self.direct else cid
            log = settings.parent / (name + ".log")
            receipt = log.with_suffix(".receipt.json")
            self.remaining.remove(receipt)
            check_json(read_json(receipt), dict(frequency_sha256=digest(row["frequency"]), sp_energy=row["sp_energy"],
                                       settings_sha256=digest(settings), output_sha256=digest(log)), receipt)
            row.update(gibbs_hartree=formats.shermo_gibbs(log), shermo_log=str(log))
        low = min(r["gibbs_hartree"] for r in records)
        rt = .00198720425864083 * self.cfg["shermo"]["T"]
        factors = [math.exp(-(r["gibbs_hartree"] - low) * 627.509474 / rt) for r in records]
        total = sum(factors)
        for row, factor in zip(records, factors):
            row["weight"] = factor / total
        records.sort(key=lambda r: r["gibbs_hartree"])
        chosen, covered = [records[0]], records[0]["weight"]
        target = self.cfg["population_coverage"]
        window, minimum = self.cfg.get("nmr_energy_window_kcal"), self.cfg.get("nmr_min_weight")
        for row in records[1:]:
            delta = (row["gibbs_hartree"] - low) * 627.509474
            if covered >= target:
                reason = f"cumulative coverage ({covered:.4f} >= {target})"
            elif window is not None and delta > float(window) + 1e-12:
                reason = f"ΔG window ({delta:.2f} > {float(window):.2f} kcal/mol)"
            elif minimum is not None and row["weight"] < float(minimum):
                reason = f"min weight ({row['weight']*100:.2f}% < {float(minimum)*100}%)"
            else:
                chosen.append(row)
                covered += row["weight"]
                continue
            self.exclusions.append(dict(id=row["id"], reason="Excluded from NMR by " + reason))
        for row in chosen:
            row["nmr_weight"] = row["weight"] / covered
            self.properties(row)
        return [r["id"] for r in chosen], covered

    def properties(self, row):
        work = self.run / "conformers" / row["id"]
        geom = row["geometry"]

        def property_log(name, method):
            log = work / name / "nmr.log"
            receipt = log.parent / "receipt.json"
            self.remaining.remove(receipt)
            self.remaining.remove(log)
            _check_geometry(_verify_orca(log, self.cfg["cores"]), geom)
            check_json(read_json(receipt), dict(stage=method, status="complete", engine=orca7.REG["engine"],
                                       input_sha256=digest(log.with_suffix(".inp")), output_sha256=digest(log)),
                  receipt)
            orca7.read(log, self.cfg, method, geom)
            return str(log)

        row["nmr"] = {mid: property_log("nmr" + mid, mid) for mid in self.cfg["methods"]}
        if self.modules["coupling"]:
            row["coupling"] = dict(coupling=property_log("coupling", "JHH_fast"))
        if self.modules["ecd"]:
            row["ecd"] = {}
            for mid in self.modules["ecd_methods"]:
                path = self.resources / f"07_orca_tem{mid}_ecd.inp"
                deck = module_options.ecd_orca_text(path.read_text(encoding="utf-8"), self.cfg, geom)
                # artifact_stem uses the actual ECD subdirectory name.
                log, receipt, _ = self._stage(work / ("ecd" + mid), "ecd", deck)
                states = self.modules["ecd_states"]
                check_json(receipt, dict(stage="ecd", engine="orca", ecd_states=states), log)
                result = formats.orca_ecd_read(log)
                require(rms(geom, result["geometry"]) < 1e-4 and len(result["transitions"]) == states,
                        "Wrong ECD geometry or state count")
                row["ecd"][mid] = str(log)


def refinement(run, resources, cfg, blocks, ref, stereo, files):
    check = _Refinement(run, resources, cfg, files)
    window, limit = cfg.get("gfn2_energy_window_kcal"), cfg["max_conformers"]
    audit = {}
    pool = formats.select_ensemble(blocks, 0, window)
    if cfg.get("hbond_profile") == "polyol":
        selected, audit = polyol.stratified_selection(pool, limit, ref["mol"] if ref else None, rms,
                                                      cfg.get("hbond_reserve_slots"))
        audit["gfn2_window_kcal"] = window
        low = formats.ensemble_energy(pool[0][1])
        for record, (_, comment, _) in zip(audit.get("selected", []), selected):
            record["relative_gfn2_kcal"] = (formats.ensemble_energy(comment) - low) * 627.509474
    else:
        selected = formats.select_ensemble(blocks, limit, window)
    rows = [check.optimize(frame, ref, stereo) for frame in selected]
    kept = check.deduplicate([r for r in rows if r])
    attempted, records = check.frequencies(kept, audit)
    ids, covered = check.populations(records)
    require(not check.remaining, "Unexpected stage log or receipt")
    target = cfg["population_coverage"]
    accounting = trace(ensemble=[f"c{i:04d}" for i in range(1, len(blocks) + 1)],
                       window=[f"c{i:04d}" for i, _, _ in pool],
                       selected=[f"c{i:04d}" for i, _, _ in selected],
                       optimized=[r["id"] for r in rows if r], unique=[r["id"] for r in kept],
                       frequency=attempted, records=records, chosen=ids, covered=covered)
    result = dict(dft_selected=len(selected), coverage_within_computed_ensemble=covered,
                  target_population_coverage=target, actual_nmr_coverage=covered,
                  coverage_shortfall=covered < target - 1e-9, records=records, nmr_ids=ids,
                  exclusions=check.exclusions, weight_model="orca_shermo_free_energy",
                  **({"hbond_selection": audit} if audit else {}))
    return result, accounting
