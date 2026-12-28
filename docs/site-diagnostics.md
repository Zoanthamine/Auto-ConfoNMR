# Personal sites and task checks

From the source directory, run `python site_doctor.py`. This standard-library
entry point works before installing RDKit. It checks the selected Python
in isolated mode, imports the Studio chemistry bindings, checks application
files and the working directory, and briefly binds a loopback socket.
It never launches WSL. Use an activated environment with the packages
installed in it. Python's isolated mode ignores PYTHONPATH and the user site.

## Pick the work you want to do

| Command after `python site_doctor.py` | What it checks |
| --- | --- |
| `model` (default) | Structure editing and export. No cluster or ORCA required. |
| `quick` | New sampling with CREST, Open Babel and isostat, with a source structure. |
| `quick-xyz` | Standalone electronic weighting of an existing GFN2 ensemble. |
| `refine-xyz` | Optimization, frequencies, single points, Shermo, deduplication and NMR. No new sampling. |
| `refine` | New sampling and the refinement checks. |
| `water` | Linux ORCA shared driver, CPU, launcher version and linked libraries. |
| `--pbs /absolute/path/cluster.json` | Validate only the existing PBS schema. An invalid site fails explicitly. |

Use `--with-sdf` for XYZ with a reference SDF and `--project-report` for
a project that also generates the 3D report. For refinement use
`--conformers-only` to omit NMR, `--coupling` for J and `--ecd 01 02`
to select specific ECD methods. The diagnostic checks site capabilities.
Use `python nmrflow.py check /path/to/job.json` on the target host for
the actual inputs, energy labels, methods and scientific options. A job
uses its own configuration and resources, independently of personal sites.

## Trust and persistence

Use absolute paths to trusted, already installed software. The doctor can
run the selected Python, Open MPI version command and Linux loader diagnostics.
Never take paths or commands from an imported project. Neither a software
installation nor queue access is part of these checks.

~~~sh
python site_doctor.py quick --crest /opt/crest/crest --obabel /opt/env/bin/obabel --isostat /opt/helpers/isostat
python site_doctor.py model --python /opt/env/bin/python --work-root /work --save laptop
python site_doctor.py model --site laptop
~~~

Use `--xtb` with `--xtb-data` if the installation calls for an external
xTB and its parameter directory. Add `--shermo` for refinement and supply
the ORCA settings below. You may also specify `--scratch-root`.
Only `--save ID` writes the selected settings, including partial setups.
The ID starts with a lowercase ASCII letter or digit and can contain
lowercase letters, digits, underscores and hyphens (64 characters maximum).
Version 1 files live in `Auto-ConfoNMR/sites/ID.json` under Windows
APPDATA or XDG_CONFIG_HOME (default `~/.config` on Linux). An update
keeps the previous file as `ID.json.bak`. Restore it by copying it back
to the original filename. An invalid file gives an error. Omit `--site`
to return to export-only checks. Selecting a site grants no job permissions.

## Interpret the JSON

- `ready` covers the checked modeling prerequisites. `configured` covers
  the PBS schema only. `blocked` returns exit code 1. Review each failed
  item's status, detail and hint. Unrelated dependencies are omitted.
- `unverified` means the requested lightweight checks passed. Tools such
  as CREST are inspected as files. No production or scientific result is
  implied. External probes default to 10 seconds each. Set `--timeout`
  in seconds up to 120.
- Every call probes again. Compare per-item fingerprints to locate a
  changed executable, resolved library or template. Timestamps and durations
  are excluded. Keep JSON and logs private because they include local paths.

## Optional water calculation

For the Linux shared ORCA 7.0.0 build supported by V5, use the Open MPI
version and CPU flag specified for **your** distribution. The following
uses an example AVX2 build paired with Open MPI 4.1.8.

~~~sh
python site_doctor.py water --orca /opt/orca/orca --openmpi /opt/mpi --mpi-version 4.1.8 --cpu-flag avx2 --save water-test
~~~

The probe checks `bin/mpirun`, `orca` and `orca_leanscf_mpi`, including
the library search paths used by this test. It expects shared libraries
resolvable by `/usr/bin/ldd`. Other layouts need separate verification.

Only run the following command if authorized to use four local processes
and the installed software. Supply a new absolute directory under an
existing parent. The driver starts MPI itself. Do not wrap it in mpirun.

~~~sh
python site_doctor.py water --site water-test --confirm-smoke /work/new-water-test
~~~

This runs three B97-3c water single points, with a 120-second limit per
driver invocation. Each uses the same geometry and a single thread per
process. The inputs and logs stay in the new directory. Save stdout locally
for library paths, digests and energies. A `verified` result requires
normal termination, the supported version, consistent MPI banners for 2
and 4 processes, no parallel banner for the serial input and a total energy
span strictly below 1e-7 Eh. This verifies just the water case on this host.
