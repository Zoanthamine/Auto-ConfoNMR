"""Dependencies shared by site diagnostics and the frozen workflow's check."""


def quick_conformers(modules):
    """The electronic-weight exit in run_candidate is independent of CREST's --quick."""
    return modules["base"] == "conformers" and modules["conformer_weight"] == "gfn2_energy"


def requirements(modules, *, sampling, authoritative=False, project_report=False):
    """Use effective module_options.options and the union of all candidate needs.

    Tool names refer to software entries except for resources/isostat.
    Templates are relative to resources/. This function does no I/O.
    """
    refine = not quick_conformers(modules)
    packages = []
    tools = []
    templates = []
    if sampling:
        tools.extend(("crest", "obabel"))
    if refine:
        tools.extend(("orca", "openmpi", "shermo"))
        templates.extend((
            "03_orca_opt_tem1.inp", "03_orca_opt_tem2.inp", "04_orca_freq_tem.inp",
            "05_tem.inp", "shermo_settings.ini",
        ))
    if sampling or refine:
        tools.append("isostat")
    if sampling or refine or project_report:
        packages.append("numpy")

    # NOE can skip its auxiliary output without RDKit. An authoritative SDF,
    # J alignment and the NMR StereoCheck report need the molecular graph.
    workbook = modules["base"] == "nmr" or modules["coupling"]
    # project_console also publishes a 3D report for pure conformer projects.
    alignment = workbook or project_report
    if authoritative or alignment:
        packages.append("rdkit")
    if workbook:
        packages.append("openpyxl")
    if modules["ecd"]:
        packages.append("matplotlib")
        templates.extend(f"07_orca_tem{method}_ecd.inp" for method in modules["ecd_methods"])

    return {"packages": tuple(packages), "tools": tuple(tools), "templates": tuple(templates),
            "alignment": alignment}
