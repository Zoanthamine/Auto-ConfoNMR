"""Site-side preflight for one frozen Studio candidate. Never sends a job."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

from rdkit import Chem

import nmrflow
import v62_request
from v62_protocol import enabled, MODEL_SHA256
from orca7 import shielding_maxcore
from pbs_material import molecule
from runtime_files import PBS_ENTRY_SCRIPTS, _read_member, pbs_frozen_names
from sampling import classify_molecule, imtd_options_for


def _check(ok):
    if not ok:
        raise ValueError("Frozen PBS preflight mismatch")


def _run(p, *args, folder=None):
    # Only load the runtime already verified by Upload. Never interpolate a path
    # or a setting into shell code. CREST's dry run needs a private workdir.
    code = 'set -e; source "$1"; cd "$2"; shift 2; exec "$@"'
    result = subprocess.run(["bash", "-c", code, "pbs-check", str(p / "workflow/cluster_runtime.sh"),
                             str(folder or p), *args], cwd=p, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=50, check=True)
    return (result.stdout + result.stderr).decode("utf8", errors="replace")


def _v62_decks(p, cfg):
    """Rebuild all seven reviewed inputs, including both dense-grid rescue stages."""
    import orca7
    wf = p / "workflow/resources"
    opt = wf / "03_orca_opt_tem1.inp"
    entries = {"粗优化": nmrflow.orca_opt_freq_input(opt,cfg,variant="opt1"),
               "优化": nmrflow.orca_opt_freq_input(opt,cfg,variant="opt2"),
               "虚频补救": nmrflow.orca_opt_freq_input(opt,cfg,variant="opt3"),
               "频率": nmrflow.orca_opt_freq_input(wf/"04_orca_freq_tem.inp",cfg),
               "补救频率": nmrflow.orca_opt_freq_input(wf/"04_orca_freq_tem.inp",cfg,variant="rescue_freq"),
               "单点": nmrflow.orca_input(cfg,template=wf/"05_tem.inp")}
    decks = {"ORCA_"+k+"_模板_含坐标占位符.inp":v for k,v in entries.items()}
    decks["NMR_fast.inp"] = orca7.deck(cfg,"NMR_fast")
    _check({x.name for x in (p/"参数预览").glob("*.inp")} == set(decks))
    for name, expected in decks.items():
        body = _read_member(p, "参数预览/"+name).decode("utf8").replace("\r\n", "\n")
        _check(body == expected and body.count("* xyz 0 1") == 1 and f"%pal nprocs {cfg['cores']} end" in body)
    _check("smd true" in entries["单点"] and "DEFGRID3 TightOpt" in entries["虚频补救"]
           and "DEFGRID3 Freq" in entries["补救频率"])
    settings = nmrflow.shermo_settings(cfg, wf/"shermo_settings.ini")
    return dict(retry_sha256=sha256(entries["虚频补救"].encode()).hexdigest(),
                shermo_settings_sha256=sha256(settings.encode()).hexdigest(),
                model_sha256=MODEL_SHA256, protocol=cfg["protocol"], **cfg["v62"])


def _decks(p, cfg):
    if enabled(cfg):
        return _v62_decks(p, cfg)
    decks = {x.name.split("_", 1)[-1].split("_")[0]: x for x in (p / "参数预览").glob("*.inp")}
    tags = {"优化": ["B97-3c", "Opt"], "频率": ["B97-3c", "Freq"],
            "单点": ["wB97M-V", "def2-TZVP", "CPCM(chloroform)"],
            "fast.inp": ["NMR", "PBE0", "pcSseg-1", "CPCM(chloroform)"]}
    _check(decks.keys() == tags.keys())
    text = {k: _read_member(p, v.relative_to(p)).decode("utf8") for k, v in decks.items()}
    wf = p / "workflow/resources"
    text["retry"] = nmrflow.orca_opt_freq_input(wf / "03_orca_opt_tem2.inp", cfg)
    tags["retry"] = ["B97-3c", "Opt", "SlowConv", "MaxIter 200"]
    for name, deck in text.items():
        cap = cfg["orca_maxcore_mb"]
        effective = shielding_maxcore(cap) if name == "fast.inp" else cap
        _check(all(t in deck for t in tags[name]) and "\r" not in deck and "\ufeff" not in deck
               and deck.count("* xyz 0 1") == 1
               and re.findall(r"(?im)^\s*%maxcore[ \t]+(\d+)[ \t]*$", deck) == [str(effective)]
               and f"%pal nprocs {cfg['cores']} end" in deck)
        if name in ("优化", "频率", "retry"):
            _check("CPCM" not in deck and "SMD" not in deck)
        if name == "fast.inp":
            _check(deck.count("%eprnmr") == 1 and deck.index("%eprnmr") > deck.index("* xyz 0 1"))
        else:
            _check(re.search(r"(?m)^\* xyz 0 1 *\n\[GEOMETRY\]\n\* *$", deck))
    settings = nmrflow.shermo_settings(cfg, wf / "shermo_settings.ini")
    _check("298.15" in settings)
    return dict(retry_sha256=sha256(text["retry"].encode()).hexdigest(),
                shermo_settings_sha256=sha256(settings.encode()).hexdigest())


def _dry(p, slot, cfg, mol):
    dry = slot / "dry"
    dry.mkdir(mode=0o700)
    coords = mol.GetConformer().GetPositions()
    geom = [(a.GetSymbol(), *pos) for a, pos in zip(mol.GetAtoms(), coords, strict=True)]
    lines = [str(len(geom)), "single reviewed structure"]
    lines.extend(f"{s} {x:.8f} {y:.8f} {z:.8f}" for s, x, y, z in geom)
    xyz = ("\n".join(lines) + "\n").encode("ascii")
    (dry / "input.xyz").write_bytes(xyz)
    if enabled(cfg):
        from solvent_options import crest_alpb_solvent
        profile, cores = {"tier":"v4"}, str(cfg["cores"])
        solvent = crest_alpb_solvent(cfg)
        args = ["input.xyz", "--v4", "--gfn2//gfnff", "--chrg", "0", "--uhf", "0",
                "--ewin", "6", "--norestart", "-T", cores, "--alpb", solvent, "--noextxyz", "--dry"]
    else:
        profile = classify_molecule({"mol": mol}, geom, cfg)
        opts = imtd_options_for(cfg, profile["tier"], gfn2=True)
        _check(profile["alpb_solvent"] == "chcl3" and opts["quick"])
        cores, window = str(cfg["cores"]), opts["ewin"]
        args = ["input.xyz", "--gfn2", "-chrg", "0", "-uhf", "0", "--quick", "-ewin", str(window),
                "--norestart", "-T", cores, "--alpb", "chcl3", "-dry"]
    log = _run(p, "env", "OMP_NUM_THREADS=" + cores, cfg["software"]["crest"], *args, folder=dry)
    (dry / "crestdry.log").write_bytes(log.encode())
    if enabled(cfg):
        _check(all(k in log for k in ("Version 3.1.0", "Dry run was requested", "--v4 : iMTD-sMTD",
                                       "CREST terminated normally")) and
               set(re.findall(r"CPUs / threads\s*:\s*(\d+)\b", log)) == {cores} and
               re.search(r"(?i)Solvent\s*:\s*"+re.escape(solvent)+r"\b",log))
    else:
        _check(all(k in log for k in ("normal dry run termination", f"-T {cores} (CPUs/Threads selected)",
                                      "--alpb chcl3", "GFN2-xTB", f"{window:.4f}")))
    return dict(arguments=args, tier=profile["tier"], input_sha256=sha256(xyz).hexdigest(),
                log_sha256=sha256(log.encode()).hexdigest())


def inventory(p):
    hashes = {}
    for name in sorted(pbs_frozen_names(p)):
        raw = _read_member(p, name)
        _check(raw and b"\r" not in raw and not raw.startswith(b"\xef\xbb\xbf"))
        hashes[name] = sha256(raw).hexdigest()
    return list(PBS_ENTRY_SCRIPTS), hashes


def preflight(p, slot, site, spec):
    scripts, hashes = inventory(p)
    cfg = json.loads(_read_member(p, "job.json"))
    quick = spec["mode"] == "quick"
    modules = cfg["modules"]
    if spec["mode"] in v62_request.MODES:
        v62_request.check_job(cfg, v62_request.review(spec))
    else:
        _check((modules["base"], modules["conformer_weight"], cfg["methods"], cfg["max_conformers"]) ==
               (("conformers", "gfn2_energy", [], 4) if quick else ("nmr", "free_energy", ["NMR_fast"], 1)))
        _check((cfg["charge"], cfg["multiplicity"], cfg["solvent"], cfg["sampling_solvation"],
                cfg["gfn2_energy_window_kcal"], cfg["shermo"]["T"]) == (0, 1, "chloroform", "alpb", 4., 298.15))
        _check(cfg["sampling_engine"] == "crest_gfn2_quick" and not cfg["openconf"]["enabled"]
               and not cfg.get("allow_local_compute") and cfg.get("hbond_profile", "off") == "off"
               and cfg["opt_engine"] == "orca_b97_3c" and cfg["opt_solvation"] == "none"
               and not any(modules[k] for k in ("coupling", "ecd", "ann_pra", "dp5")))
    source = f"inputs/{spec['candidate']}.sdf"
    _check(hashes[source] == spec["sha256"])
    mol = molecule(_read_member(p, source))
    _check(mol.GetNumAtoms() == spec["atoms"])
    for name in scripts:
        _run(p, "bash", "-n", name)
    _check(json.loads(_run(p, "shellcheck", "-f", "json", *scripts)) == [])
    _run(p, site["python"], "-B", "workflow/nmrflow.py", "check", "job.json")
    sw = cfg["software"]
    _check(os.access(p / "workflow/resources/isostat", os.X_OK))
    formats = _run(p, sw["obabel"], "-L", "formats")
    _check(all(re.search("^" + key + " ", formats, re.M) for key in ("sdf", "mol2", "xyz")))
    science = dict(charge=0, multiplicity=1, atoms=mol.GetNumAtoms(), solvent=cfg["solvent"],
                   explicit_h=sum(a.GetAtomicNum() == 1 for a in mol.GetAtoms()),
                   stereo=Chem.FindMolChiralCenters(mol), methods=cfg["methods"])
    if enabled(cfg):
        version = _run(p, sw["xtb"], "--version")
        _check(re.search(r"(?i)\bxtb version\s+6\.6\.1(?![.\d])", version))
    if not quick:
        science.update(_decks(p, cfg))
        wrapper = _run(p, sw["orca"], "--check")
        _check(not any(marker in wrapper for marker in ("not found", "No such file", "failed")))
        mpi = _run(p, str(Path(sw["openmpi"]) / "bin/mpirun"), "--version")
        _check("Open MPI" in mpi or "OpenRTE" in mpi)
        science["mpi"] = mpi.splitlines()[0][:128]
    return dict(files=hashes, scientific=science, crest=_dry(p, slot, cfg, mol))
