"""Read-only V5 evidence for an already verified freeze and a stopped candidate.

The host also checks its private attempt seal. Public digests alone do not
prove ownership, permit another attempt or establish a publishable project.
"""
import hashlib
from pathlib import Path
import re

import conformer_exports
import module_options
import nmrflow as v5
from nmrflow import digest, require
import sampling
from task_requirements import quick_conformers

from candidate_identity import (INVALID_DATA, candidate_context, check_json, load_json,
                                read_json, regular_files)
from candidate_refinement import refinement


def expected_identity(project, candidate):
    """Reconstruct V5's identity even for a failed attempt with no manifest."""
    try:
        return candidate_context(Path(project), candidate)[-1]
    except INVALID_DATA as exc:
        raise ValueError("Invalid V5 candidate identity") from exc


def _crest(stage, name, elements):
    """Read the validation record without invoking the sampling writer."""
    path = stage / name
    log = (stage / "crest.log").read_text(encoding="utf-8", errors="replace")
    require(re.search("CREST terminated normally|normal termination of CREST", log, re.I),
            "Unfinished CREST stage")
    raw = v5.xyz_read(path)
    check_json([a[0] for a in raw[0][1]], elements, "CREST atom order")
    kept, indices, rejected = [], [], []
    for i, block in enumerate(raw, 1):
        if v5.ensemble_energy(block[0]) == 1.0:
            rejected.append(dict(block=i, reason="CREST failed-optimization placeholder (1.0 Eh)"))
        else:
            indices.append(i)
            kept.append(block)
    expected = dict(raw_file=name, raw_sha256=digest(path), energy_unit="Eh", status="validated",
                    input_blocks=len(raw), accepted_blocks=len(kept),
                    accepted_block_indices=indices, rejected=rejected)
    check_json(read_json(stage / "crest_validation.json"), expected, stage)
    require(kept, "Empty CREST ensemble")
    return kept


def _representatives(tagged, blocks, cfg):
    mapping = sampling._gfn2_cluster_sources(tagged, blocks, cfg)
    representatives = {row["representative_input_frame"] for row in mapping["clusters"]}
    require(None not in representatives and len(representatives) == len(blocks),
            "Cluster output lacks a distinct input representative")
    return mapping


def _openconf(folder, cfg, report, elements, ref):
    """Only a successful independent refinement contributes an OpenConf pool."""
    settings = cfg.get("openconf") or {}
    summary = report["source_summary"]
    data = summary["openconf"]
    status = data["status"]
    contributed = status == "ok"
    fallback = status == "mdopt_fallback_to_crest"
    check_json(report["openconf_mdopt_fallback"], fallback, "OpenConf fallback")
    require(("OpenConf" in summary["initial_pool_sources"]) == contributed
            and ("OpenConf-GFN2" in report["stereochemistry_rejections"]) == contributed,
            "Unexpected OpenConf contribution")
    receipt = folder / "openconf_report.json"
    candidates = folder / "openconf_candidates.xyz"
    pool = folder / "gfn2_openconf_pool.xyz"
    stage = folder / "gfn2_openconf"
    if not contributed and not fallback:
        require(not any(p.exists() for p in (pool, candidates, stage)), "Unexpected OpenConf files")
    if not settings.get("enabled", True):
        check_json(data, dict(enabled=False, status="disabled", generated=0, accepted=0), "disabled OpenConf")
        require(not receipt.exists(), "Unexpected OpenConf report")
        return

    check_json(read_json(receipt), data, "OpenConf report")
    maximum = sampling.openconf_max_out(settings)
    count = data["generated"]
    require(type(count) is int and 0 <= count <= maximum, "Invalid OpenConf count")
    warning = data["warning"]
    require((warning is None if contributed else isinstance(warning, str) and warning.strip()),
            "Invalid OpenConf warning")
    expected = dict(enabled=True, status=status, generated=count, accepted=0, warning=warning,
                    preset=settings.get("preset", "ensemble"), max_out=maximum,
                    random_seed=settings.get("random_seed", 64281))
    unsupported = set(elements) - sampling.FREE_SASA_ELEMENTS
    if unsupported and ref is not None:
        require(status == "skipped_unclassifiable_elements" and count == 0, "Unsafe OpenConf elements")
    elif contributed or fallback:
        # V5 deletes the raw generator file. Verify the retained structures,
        # their count and the exact bytes handed to the independent mdopt.
        frames = v5.xyz_read(candidates)
        require(ref is not None and len(frames) <= count, "Invalid OpenConf candidates")
        _, rejected = sampling.filter_rdkit_chemistry(frames, ref)
        require(not rejected and all(re.fullmatch(r"source=OpenConf conf_id=\d+", c) for c, _ in frames),
                "Invalid OpenConf atom or frame identity")
        check_json(digest(candidates), digest(pool), "OpenConf refinement pool")
        check_json(digest(pool), digest(stage / "input.xyz"), "OpenConf refinement input")
        expected.update(accepted=len(frames), rejected=count-len(frames))
        if fallback:
            expected["openconf_mdopt_fallback"] = True
        else:
            check_json(summary["initial_pool_sources"]["OpenConf"], len(frames), "OpenConf pool count")
    else:
        require(status == "fallback_to_crest", "Unexplained OpenConf status")
    check_json(data, expected, "OpenConf settings or counts")


def _sample(folder, cfg, identity, report, elements, ref, stereo):
    final = folder / "gfn2.xyz"
    receipt = dict(source_sha256=identity["input_sha256"], output_sha256=digest(final))
    if "sdf_sha256" in identity:
        receipt["sdf_sha256"] = identity["sdf_sha256"]
    check_json(read_json(folder / "receipt.json"), receipt, "sampling receipt")
    check_json(digest(folder / "gfn2/cluster.xyz"), receipt["output_sha256"], "GFN2 cluster")
    blocks = v5.xyz_read(final)
    engine = cfg.get("sampling_engine", "crest_gff_gfn2")
    fallback = report["fallback_used"]
    require(type(fallback) is bool and (not fallback or
            (engine == "crest_gff_gfn2" and cfg.get("sampling_auto_fallback", True)
             and report["fallback_reason"])), "Invalid sampling fallback")
    effective = "crest_gfn2_quick" if fallback else engine
    summary = report["source_summary"]
    for data in (report, summary):
        check_json((data["sampling_engine"], data["effective_engine"], data["gfn2_final_count"]),
                   (engine, effective, len(blocks)), "sampling branch")
    stage, label = (("crest_gff", "CREST-GFF") if effective == "crest_gff_gfn2"
                    else ("crest_gfn2", "CREST-GFN2"))
    check_json(digest(folder / stage / "input.xyz"), digest(folder / "input.xyz"), "CREST input")
    raw = _crest(folder / stage, "crest_conformers.xyz", elements)
    passed, rejected = sampling._filter_chemistry_soft(raw, ref, stereo)
    check_json(read_json(folder / stage / "receipt.json"),
               dict(stage=stage, raw_count=len(raw), filtered_count=len(passed)), stage)
    check_json(report["stereochemistry_rejections"].get(label, []), rejected, label)
    require(passed, "Empty filtered CREST ensemble")
    if stage == "crest_gff":
        check_json([report["gff_raw_count"], report["gff_filtered_count"]],
                   [len(raw), len(passed)], "GFF counts")
        checked = (folder / stage / "stereo_checked.xyz").read_text(encoding="utf-8")
        require(checked == "".join(v5.xyz_text(g, c) for c, g in passed), "Changed GFF input")
        limit = cfg.get("sampling_gfn2_max_frames")
        if limit is None:
            limit = sampling.DEFAULT_GFN2_MAX_FRAMES
        reduced = 0 < limit < len(passed)
        check_json(report["gff_preclustered"], reduced, "GFF preclustering")
        if reduced:
            reduced_blocks = v5.xyz_read(folder / stage / "cluster.xyz")
            _representatives([(label, c, g) for c, g in passed], reduced_blocks, cfg)
            passed = reduced_blocks
            if len(passed) > limit:
                passed = sorted(passed, key=lambda b: v5.ensemble_energy(b[0]))[:limit]
        check_json(report["gff_sent_to_gfn2"], len(passed), "GFF pool size")
    pool_text = (folder / "gfn2_crest_pool.xyz").read_text(encoding="utf-8")
    require(pool_text == "".join(v5.xyz_text(g, c) for c, g in passed), "Changed CREST pool")
    _openconf(folder, cfg, report, elements, ref)
    pools = summary["initial_pool_sources"]
    tagged = []
    for source, key in ((label, "gfn2_crest"), ("OpenConf", "gfn2_openconf")):
        if source == "OpenConf" and source not in pools:
            continue
        pool = folder / (key + "_pool.xyz")
        check_json(len(v5.xyz_read(pool)), pools[source], key)
        check_json(digest(pool), digest(folder / key / "input.xyz"), key)
        raw = _crest(folder / key, "crest_ensemble.xyz", elements)
        kept, rejected = sampling._filter_chemistry_soft(raw, ref, stereo)
        check_json(report["stereochemistry_rejections"]["GFN2" if source == label else "OpenConf-GFN2"],
                   rejected, key)
        require(kept, "No retained GFN2 structures")
        tagged.extend((source, c, g) for c, g in kept)
    checked = (folder / "gfn2/stereo_checked.xyz").read_text(encoding="utf-8")
    require(checked == "".join(v5.xyz_text(g, c) for _, c, g in tagged), "Changed cluster input")
    check_json(summary["gfn2_true_sources"], _representatives(tagged, blocks, cfg),
               "GFN2 source mapping")
    return blocks


def _ensemble(folder, cfg, identity, source):
    elements = v5.validate_input_structure(source, cfg)
    serials = range(1, len(elements) + 1)
    report = read_json(folder / "sampling.json")
    direct = source.suffix == ".xyz"
    original = v5.xyz_read(source if direct else folder / "input.xyz")
    geom = original[0][1]
    check_json([a[0] for a in geom], elements, "converted atom order")
    stereo = []
    if source.suffix == ".pdb":
        atoms = [line for line in source.read_text(encoding="utf-8", errors="replace").splitlines()
                 if line.startswith(("ATOM  ", "HETATM"))]
        serials = [int(line[6:11]) for line in atoms]
        coords = [[line[76:78].strip().title(), float(line[30:38]), float(line[38:46]), float(line[46:54])]
                  for line in atoms]
        require(v5.rms(coords, geom) < 1e-3, "PDB conversion changed geometry")
        stereo = sampling.pdb_stereocenters(source, geom)
        check_json(read_json(folder / "stereocenters.json"), stereo, "PDB stereocenters")
    expected = [dict(input_serial=s, calculation_atom=i, element=e)
                for i, (s, e) in enumerate(zip(serials, elements, strict=True), 1)]
    check_json(read_json(folder / "atom_map.json"), expected, "atom mapping")
    ref = sampling._load_rdkit_ref_mol(source, folder / "molecule.mol2", geom, cfg["charge"])
    check_json(report["reference_graph"], sampling.reference_metadata(ref, source), "reference graph")
    check_json(report["rdkit_topology_filter"], ref is not None, "topology filter")
    if source.suffix == ".sdf":
        mol = ref["mol"]
        coords = [[a.GetSymbol(), *mol.GetConformer().GetAtomPosition(a.GetIdx())] for a in mol.GetAtoms()]
        require(v5.rms(coords, geom) < 1e-3, "SDF conversion changed geometry")
    if direct:
        check_json(report, dict(protocol="external_xyz", atom_reference=str(source),
                                 input_frame_count=len(original), input_energy_model=cfg.get("input_energy_model"),
                                 reference_graph=sampling.reference_metadata(ref, source),
                                 rdkit_topology_filter=ref is not None), "external XYZ evidence")
        require(not (folder / "receipt.json").exists(), "Unexpected XYZ sampling receipt")
        blocks = original
    else:
        require(len(original) == 1 and report["protocol"] == "Auto_ConfoNMR_V4.2_crest_imtd",
                "Unexpected sampling protocol")
        blocks = _sample(folder, cfg, identity, report, elements, ref, stereo)
    _, rejected = sampling._filter_chemistry_soft(blocks, ref, stereo)
    require(not rejected, "Invalid ensemble connectivity or stereochemistry")
    return blocks, ref, stereo


def _inspect(root, candidate):
    cfg, source, resources, identity = candidate_context(root, candidate)
    run = Path(cfg["output"]) / candidate
    files = set(regular_files(run))
    manifest = (run / "conformers.json").read_bytes()
    sha = hashlib.sha256(manifest).hexdigest()
    check_json(read_json(run / "state.json"), dict(identity=identity, status="complete", conformers_sha256=sha),
               "state or manifest digest")
    actual = load_json(manifest)
    # A valid V5 extension still needs its own new property receipts.
    check_json(v5.calculation_config(actual["config"]), identity["config"], "manifest configuration")
    blocks, ref, stereo = _ensemble(run / "sampling", cfg, identity, source)
    if quick_conformers(module_options.options(cfg)):
        require(source.suffix != ".xyz" or cfg["input_energy_model"] == "gfn2",
                "Unknown external energy model")
        rows = conformer_exports.electronic_records(blocks, cfg["shermo"]["T"])
        accounting = dict(weight_sum=sum(row["weight"] for row in rows))
        require(abs(accounting["weight_sum"] - 1) < 1e-8, "Unnormalized GFN2 populations")
        result = dict(records=rows, dft_selected=0, coverage_within_computed_ensemble=1.0,
                      weight_model="gfn2_electronic_energy", nmr_ids=[], exclusions=[])
        require(not (run / "conformers").exists(), "Unexpected DFT artifacts")
    else:
        result, accounting = refinement(run, resources, cfg, blocks, ref, stereo, files)
    expected = dict(candidate=candidate, config=cfg, ensemble_total=len(blocks), **result)
    check_json(actual, expected, "conformer manifest")
    return dict(candidate=candidate, conformers_sha256=sha, ensemble_total=len(blocks), accounting=accounting,
                records=len(result["records"]), dft_selected=result["dft_selected"],
                weight_model=result["weight_model"], nmr_ids=result["nmr_ids"],
                coverage_within_computed_ensemble=result["coverage_within_computed_ensemble"])


def inspect_candidate(project, candidate):
    """Return compact scientific evidence. Never call the V5 resume path."""
    try:
        return _inspect(Path(project), candidate)
    except INVALID_DATA as exc:
        raise ValueError("Invalid or missing V5 evidence") from exc
