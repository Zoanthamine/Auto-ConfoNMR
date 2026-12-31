"""Generate or check offline candidate locks. Invoke with CPython 3.12 from the source tree."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "distribution"
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from runtime_files import _read_member, runtime_paths
from site_doctor import task_needs
from test_supply_verify import TARGETS

# Human-reviewed additions to the existing project snapshot. Never glob membership.
COMMON = """
project_freeze managed_publication v62_setup v62_request
attempt_artifacts candidate_accounting candidate_evidence candidate_identity candidate_refinement
effective_plan ledger_capacity ledger_dispatch ledger_project ledger_store local_ledger local_project
managed_host managed_jobs managed_recovery managed_reports managed_resources managed_unit managed_v5
managed_views orca_smoke personal_site plan_protocol resource_budget site_doctor site_probes
managed_contract managed_service managed_linux verified_ensemble wsl_control wsl_delivery wsl_protocol
local_compute local_compute_checks local_provision local_maintenance local_target local_refine local_refine_mpi local_refine_archive
"""
DESKTOP = """
v62_desktop
studio_engine site_service site_adapters native_task_reader release_summary studio_control studio_delivery studio_projects
studio_reports studio_runs studio_setup studio_tasks studio_viewer studio_wizard task_host
task_page task_query web_studio wsl_channel wsl_jobs wsl_mirror wsl_storage
desktop_host desktop_bootstrap studio_pages studio_environment studio_requests studio_task_view report_delivery
component_cache supply_verify quick_upgrade download_sources settings_transfer
local_desktop local_port local_windows local_windows_channel local_windows_native
pbs_access pbs_environment pbs_resources pbs_project pbs_dispatch pbs_monitor
pbs_release pbs_delivery pbs_wizard pbs_panel
pbs_inspection pbs_ssh pbs_probe pbs_readonly
pbs_live pbs_live_panel pbs_live_ssh pbs_gateway pbs_live_contract pbs_material
pbs_station pbs_site_policy pbs_preflight pbs_live_status
pbs_report_site pbs_report_library pbs_reports
"""
PAGES = """
assignments.js destination.js locale.js model-options.js model-payload.js model-state.js pbs-plan.js
environment.css environment.html environment.js model-setup.js
local-setup.css local-setup.html local-setup.js source-panel.js settings.js
portable.js report-preview.js report-zip.js requests.js tasks.css tasks.html tasks.js wizard-requests.js
wizard-state.js wizard.css wizard.html wizard.js workbench.css workbench.html workbench.js
"""
REMOTE = "wsl_entry"
SIGNING = "no-approved-signed-release"
BUNDLE = "confonmr-resources/"
HELPERS = {"xtb": "bin/xtb", "shermo": "bin/Shermo", "isostat": "isostat"}


def encode(value):
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def measure(raw):
    return dict(bytes=len(raw), sha256=sha(raw))


def manifests():
    common = runtime_paths(pbs=False)
    pbs = runtime_paths(pbs=True)
    documents = {"snapshot": dict(files=sorted(common), pbs_extra=sorted(pbs - common),
                                  site_only=["resources/isostat"],
                                  pbs_generated=["config/cluster.json", "cluster_runtime.sh"],
                                  pbs_rendered=["run_nmr.pbs"])}
    for role, modules in [("desktop", DESKTOP), ("remote", REMOTE)]:
        files = pbs | {name + ".py" for name in (COMMON + modules).split()}
        if role == "desktop":
            files = files.union("studio_assets/" + name for name in PAGES.split())
        documents[role] = dict(files=sorted(files))
    inventory = {}
    for name, doc in documents.items():
        files = doc["files"] + doc.get("pbs_extra", [])
        for path in files:
            if (path.startswith(("test_", "tests/", "config/", "distribution/", "prototypes/", BUNDLE))
                    or ".." in path.split("/") or not re.fullmatch(r"[\w./-]+", path)
                    or path.startswith("/") or path.endswith((".exe", ".dll", ".so", ".xz"))):
                raise ValueError("forbidden application member: " + path)
            if path not in inventory:
                inventory[path] = measure(_read_member(ROOT, path))
        doc.update(schema=1, role=name, tree=dict(
            sha256=sha(encode({p: inventory[p] for p in files})),
            bytes=sum(inventory[p]["bytes"] for p in files)))
    return documents, inventory


def resources():
    sums = _read_member(ROOT, BUNDLE + "SHA256SUMS.txt")
    declared = {line[66:]: line[:64] for line in sums.decode().splitlines()}
    db = json.loads(_read_member(ROOT, BUNDLE + "SOURCES.json"))
    expected = {f["file"]: dict(bytes=f["bytes"], sha256=f["sha256"]) for f in db["files"]}
    if set(declared) != expected.keys() | {"SOURCES.json"} or len(declared) != len(sums.splitlines()):
        raise ValueError("resource declarations disagree")
    measured = {"SHA256SUMS.txt": measure(sums)}
    for name, digest in declared.items():
        if not re.fullmatch(r"[\w.+/-]+", name) or name.startswith("/") or ".." in name.split("/"):
            raise ValueError("invalid helper path")
        data = _read_member(ROOT, BUNDLE + name)
        observed = measure(data)
        if observed["sha256"] != digest or observed != expected.get(name, observed):
            raise ValueError("resource drift: " + name)
        if name in HELPERS.values():
            if not data.startswith(b"\x7fELF\x02\x01") or data[18:20] != b"\x3e\x00":
                raise ValueError("expected 64-bit little-endian ELF for x86-64")
            observed["format"] = "ELF-x86_64"
        measured[name] = observed
    for item in db["source_archives"]:
        if item["name"].endswith(".sha256"):
            continue  # Upstream checksum record, not a bundled file.
        name, = [p for p in measured if p.startswith("sources/") and Path(p).name == item["name"]]
        if any(measured[name][k] != item[k] for k in ("bytes", "sha256")):
            raise ValueError("source hash mismatch")
        measured[name]["source"] = item["url"]
    return measured


def capabilities():
    cases = {
        "model": ("model", {}), "sdf-quick": ("quick", {}),
        "xyz-refine": ("refine-xyz", {}), "sdf-refine": ("refine", {}),
        "xyz-free-energy": ("refine-xyz", {"base": "conformers"}),
        "xyz-j": ("refine-xyz", {"base": "conformers", "coupling": True}),
        "xyz-ecd": ("refine-xyz", {"ecd": True, "ecd_methods": ["01", "02", "03"]}),
        "xyz-noe-spectrum": ("refine-xyz", {"noe": True, "spectra": True}),
    }
    result = {}
    for label, (task, modules) in cases.items():
        query = dict(task=task, modules=modules, with_sdf=task.endswith("-xyz"), project_report=task != "model")
        needs = task_needs(**query)
        conditional = {}
        if "crest" in needs["tools"]:
            conditional["xtb"] = "site selects external xTB; require share/xtb/param_gfn2-xtb.txt"
            conditional["openconf"] = "optional sampling pool only when configured"
        result[label] = dict(query=query, requirements=needs, conditional=conditional,
                             requires=["application", "python", *needs["packages"], *needs["tools"]])
    result["model"]["requires"] += ["playwright", "chromium", "openpyxl", "matplotlib"]
    result["population"] = dict(requires=["application", "python", "numpy", "scipy", "rdkit"],
                                source="population_sensitivity.py")
    result["tests"] = dict(requires=["python", "numpy", "rdkit", "openpyxl", "matplotlib", "scipy",
                                     "playwright", "chromium-headless-shell", "ssh-keygen"],
                           source=".github/workflows/v5-baseline.yml + tests/test_supply.py")
    return result


def component(version, source, license_text, verification, *, deps=(), artifact=None, observed=None,
              distribution="approved-fetch", blockers=(), **extra):
    # A measured file is not permission. Nulls are deliberate, not solver inputs.
    return dict(version=version, source=source, license=license_text, dependencies=sorted(set(deps)),
                verification=verification, distribution=distribution, artifact=artifact, observed=observed,
                rollback=None, blockers=[SIGNING, *blockers], **extra)


def python_stack(host, observations, desktop):
    historical = host == "ubuntu"
    obs = observations[host]
    rows = {}
    if historical:
        rows["python"] = component(obs["python"], "native historical interpreter", None,
            "CPython 3.12 ABI and shared libraries", observed=obs["tools"]["python"], deps=["host"],
            blockers=["native-runtime-archive-and-runtime-dependencies-unverified"])
    else:
        def key(name):
            return "host" if name.startswith("__") else ("python" if name == "python" else "conda-" + name)
        for name, rec in obs["conda"].items():
            if not rec["checked"]:
                raise ValueError("unverified cache record")
            rows[key(name)] = component(rec["version"], rec["source"], rec["license"],
                "exact cached archive SHA-256, size and package metadata",
                deps=[key(d) for d in rec["dependencies"]],
                artifact={k: rec[k] for k in ("sha256", "bytes")},
                observed=obs["executable"] if name == "python" else None,
                blockers=["channel-and-redistribution-review"])
    # Native ABI/package data is incomplete. Reuse dependency *expectations* only.
    catalog = observations["wsl" if historical else host]["packages"]
    for name, rec in catalog.items():
        if (desktop and name == "openbabel-wheel") or (not desktop and name in {"playwright", "greenlet"}):
            continue
        version = obs["versions"][name] if historical else rec["version"]
        rows[name] = component(version, f"https://pypi.org/project/{name}/{version}/",
            None if historical else rec["license"],
            "pin wheel bytes, tag, notices, native libraries and import bindings",
            deps=["python", *rec["dependencies"]],
            observed=None if historical else rec["installed"], tags=[] if historical else rec["tags"],
            blockers=["wheel-origin-hash-and-notices-unverified"])
    return rows


def compute_stack(obs, assets):
    rows = {}
    evidence = obs["tools"]
    for name, version, verify in [
        ("crest", "3.0.2", "CREST binary, version and linked libraries"),
        ("obabel", "3.1.0", "CLI version, actual ELF, SDF/MOL2/XYZ format plugins and data"),
        ("openmpi", "4.1.8", "mpirun, worker links, libmpi paths and communication under separate approval"),
    ]:
        details = dict(evidence[name])
        if name == "obabel" and "obabel_binary" in evidence:
            details["binary"] = evidence["obabel_binary"]
        if name == "openmpi" and "openmpi_source_sha256" in obs:
            details["source_sha256"] = obs["openmpi_source_sha256"]
        rows[name] = component(version, "existing Linux installation", None, verify,
            deps=["host", *(["openbabel-wheel"] if name == "obabel" else [])], observed=details,
            distribution="local-only", blockers=["source-and-redistribution-unconfirmed"])
    rows["orca"] = component("7.0.0", "authorized existing installation or user-owned local archive only",
        "vendor entitlement required", "owner permission, Linux AVX2 build, matching launcher and worker links",
        deps=["openmpi", "host"], distribution="user-import",
        blockers=["no-redistribution", "local-authority-and-vendor-provenance-required"])
    for name, version, notice, check in [
        ("isostat", None, "notices/Molclus_LICENSE.txt", "version, source, copy rights, execute bit and libraries"),
        ("shermo", "2.4.1", "notices/Shermo_LICENSE.txt", "origin, terms, citation, settings and libraries"),
        ("xtb", "6.6.1", "licenses/xtb-6.6.1/", "sources, notices, ELF, GFN2 parameters and XTBPATH"),
    ]:
        files = [p for p in assets if p.startswith(("licenses/", "sources/", "share/"))] if name == "xtb" else [notice]
        rows[name] = component(version, BUNDLE + HELPERS[name], BUNDLE + notice, check,
            deps=["host"], observed=assets[HELPERS[name]], notices_and_data=sorted(files),
            distribution="local-only", blockers=["binary-origin-and-terms-review",
                *(["unknown-version", "no-copy-grant-confirmed"] if name == "isostat" else [])])
    rows["openconf"] = component(None, None, None, "optional module identity and RDKit FreeSASA support",
        deps=["rdkit"], distribution="local-only", blockers=["no-approved-version-or-source"])
    if "elf" in obs:
        files = obs["elf"]["files"]
        for key in (*HELPERS, "openmpi", "obabel", "crest"):
            measured = rows[key]["observed"]
            binary = measured["binary"] if key == "obabel" else measured
            if any(binary[k] != files[key][k] for k in ("sha256", "bytes", "format")):
                raise ValueError("ELF observation drift: " + key)
            rows[key]["needed_libraries"] = files[key]["needed"]
        rows["obabel"]["plugins"] = [x + "format.so" for x in ("mdl", "mol2", "xyz")]
        for key, version, libs in [
            ("libc6", obs["elf"]["packages"]["libc6"],
             ("ld-linux-x86-64.so.2", "libc.so.6", "libm.so.6", "libpthread.so.0", "libdl.so.2")),
            ("libgcc-s1", obs["elf"]["packages"]["libgcc-s1"], ("libgcc_s.so.1",)),
        ]:
            rows[key] = component(version, "WSL installed system libraries", None,
                "compare actual loader resolution with observed candidates", distribution="local-only",
                deps=["host"], blockers=["runtime-resolution-unverified"], libraries=list(libs))
            for row in rows.values():
                if set(libs).intersection(row.get("needed_libraries", ())):
                    row["dependencies"] = sorted([*row["dependencies"], key])
    return rows


def platform_lock(target, documents, observations, assets, cases):
    host, role = target.split("-")
    desktop = role == "desktop"
    manifest = "desktop" if desktop else "remote"
    rows = python_stack(host, observations, desktop)
    rows["host"] = component(None, "target operating system", None,
        "system library versions, architecture, CPU and filesystem features", distribution="local-only",
        blockers=["target-system-inventory-required"])
    rows["application"] = component((ROOT / "VERSION").read_text().strip(), "manifests/" + manifest + ".json",
        "LICENSE + LICENSE_NOTICE.md", "file-index.json tree digest and import closure", deps=["python"],
        observed=documents[manifest]["tree"], distribution="bundle", blockers=["no-frozen-release-archive"])
    if desktop:
        engine = observations["windows" if host == "windows" else "wsl"]["browser"]
        rows["chromium"] = component(engine["version"], "Playwright browsers.json revision " + engine["revision"],
            None, "full graphical browser, third-party notices, runtime libraries and visible window",
            deps=["playwright", "host"], blockers=["release-browser-not-approved", "distribution-review-required"])
    else:
        rows.update(compute_stack(observations[host], assets))
    groups = {}
    for name, case in cases.items():
        if name == "tests" or (desktop and name not in ("model", "population")) or (not desktop and name == "model"):
            continue
        pending = case["requires"].copy()
        closure = set()
        while pending:
            key = pending.pop()
            if key not in closure:
                closure.add(key)
                pending.extend(rows[key]["dependencies"])
        groups[name] = sorted(closure)
    for key, row in rows.items():
        # Qualification records must not be promoted to a release pin. The
        # observed executable/tree can differ from the redistributable archive.
        basis = "artifact" if row["artifact"] else "observed" if row["observed"] else None
        evidence = row[basis] if basis else {}
        row["review"] = dict(
            platform=target, measurement=basis, bytes=evidence.get("bytes"), sha256=evidence.get("sha256"),
            license_basis=row["license"] or "pending verification, redistribution disabled",
            affected=sorted(k for k, names in groups.items() if key in names or key in cases[k].get("conditional", {})),
            scope="qualification evidence only, consult the actual INTERNAL-TEST image for installed versions",
            pending=[field for field, value in (("version", row["version"]), ("source", row["source"]),
                     ("bytes", evidence.get("bytes")), ("sha256", evidence.get("sha256"))) if value is None],
            fallback=("use modelling or sampling until a licensed local import is verified"
                      if key == "orca" else "keep previous verified version, recheck matching offline kit"),
            acquisition="disabled", route={"approved-fetch": "pending", "user-import": "user-import",
                "bundle": "bundle", "local-only": "verify-local"}[row["distribution"]])
    return dict(schema=1, target=target, architecture="x86_64", platform=host,
                download_enabled=False, status="blocked-candidate", rollback="retain previous verified installation",
                components=rows, capabilities=groups)


def sbom(locks):
    components, deps = [], []
    for target, lock in locks.items():
        for key, row in sorted(lock["components"].items()):
            ref = f"{target}/{key}"
            properties = {"target": target, "architecture": lock["architecture"],
                          "route": row["distribution"], "blocked": ",".join(row["blockers"]),
                          "source": row["source"], "license-evidence": row["license"]}
            if row["observed"] is not None:
                properties["observed-sha256"] = row["observed"]["sha256"]
            item = {"bom-ref": ref, "name": key, "type": "library",
                    "properties": [dict(name="confonmr:" + k, value=v) for k, v in properties.items() if v]}
            if key in ("application", "python", "orca", "crest", "obabel", "chromium", *HELPERS):
                item["type"] = "application"
            elif key == "host":
                item["type"] = "operating-system"
            if row["version"]:
                item["version"] = row["version"]
            if row["artifact"]:
                item["hashes"] = [{"alg": "SHA-256", "content": row["artifact"]["sha256"]}]
            components.append(item)
            deps.append({"ref": ref, "dependsOn": [target + "/" + k for k in row["dependencies"]]})
    return dict(bomFormat="CycloneDX", specVersion="1.5", version=1, components=components, dependencies=deps)


def build(*, check):
    observed = json.loads((DIST / "observations.json").read_bytes())
    documents, index = manifests()
    assets = resources()
    cases = capabilities()
    locks = {t: platform_lock(t, documents, observed, assets, cases) for t in TARGETS}
    outputs = {"file-index": index, "helper-index": assets, "capabilities": cases,
               "sbom.cdx": sbom(locks), **{"manifests/" + k: v for k, v in documents.items()},
               **{"locks/" + k: v for k, v in locks.items()}}
    for name, doc in outputs.items():
        path = DIST / (name + ".json")
        data = encode(doc)
        if check:
            if path.read_bytes() != data:
                raise ValueError("stale or modified inventory: " + name)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    # The bootstrapper is distributed separately from the activated app. A
    # modified index by itself cannot authorize additional installation files.
    installer = ROOT / "installer.py"
    payload = {name: index[name] for name in documents["desktop"]["files"]}
    pin = sha((json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode())
    source = installer.read_text(encoding="utf-8")
    updated, matches = re.subn(r'^DESKTOP_PIN = "[0-9a-f]{64}"$', f'DESKTOP_PIN = "{pin}"',
                               source, flags=re.M)
    if matches != 1 or (check and updated != source):
        raise ValueError("missing or stale installer pin")
    if not check:
        installer.write_text(updated, encoding="utf-8", newline="\n")
    return dict(application_files=len(index), helper_files=len(assets), lock_components={
        t: len(doc["components"]) for t, doc in locks.items()}, download_enabled=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="replace generated candidate indexes after review")
    print(json.dumps(build(check=not parser.parse_args().write), sort_keys=True))
