# V5 offline regression tests

From the repository root, use Python 3.12 with assertions enabled.

~~~sh
python -m pip install -r requirements.txt scipy
python tests/run_offline.py
python -m unittest discover -s tests -p "test_pbs*.py" -v
python -m unittest discover -s tests -p "test_portable*.py" -v
python -m unittest discover -s tests -p "test_site*.py" -v
python -m unittest discover -s tests -p "test_plan*.py" -v
python -m unittest discover -s tests -p "test_freeze*.py" -v
python -m unittest discover -s tests -p "test_ledger*.py" -v
python -m unittest discover -s tests -p "test_managed*.py" -v
python -m unittest discover -s tests -p "test_recovery*.py" -v
python -m unittest discover -s tests -p "test_report*.py" -v
python -m unittest discover -s tests -p "test_wsl*.py" -v
python -m unittest discover -s tests -p "test_studio_control.py" -v
python -m unittest discover -s tests -p "test_studio_attachments.py" -v
~~~

The installation step needs a package source. All test commands run offline.
The first runs all four README examples as separate processes, then checks the
exported, explicitly simulated report. To keep that report, pass
`--report ../my-new-demo` to the first test command. Use a new path outside
the checkout. Do not use `-O` or `PYTHONOPTIMIZE`.
Review logs and saved reports for local paths and hostnames before sharing.

The freeze tests cover local consent, INI round trips, rendered inputs, drift,
concurrent creation, installation files and a read-only PBS snapshot check.
Linux submission tests use fake scheduler commands. Maintainers can follow the
[PBS site procedure](../docs/pbs-site-check.md) separately.

The [local ledger tests](../docs/local-ledger.md) create independent temporary
stores. Use a local temporary filesystem on Linux. These tests run isolated
Python clients, including deliberately interrupted children, and a simulated
worker. They do not use a personal ledger, a scheduler or real calculations.

The [recovery suite](../docs/candidate-recovery.md) exercises migration, artifact
verification, explicit retry and per-stage populations. Linux also runs detached
guardians with tool doubles, linked file tests and kernel lock contention.

The site suite uses temporary preferences, an empty Python environment, fake
tools, synthetic dependency listings and simulated ORCA output. It verifies
the confirmation boundary without running any chemistry. The separate
[water test](../docs/site-diagnostics.md) is for a trusted Linux installation only.

The [plan suite](../docs/effective-plan.md) uses synthetic Studio structures,
injected resource observations and in-memory changes to calibration data.
It exercises both the preview and confirmation paths without a queue or solver.

The PBS suite needs neither a site configuration nor a scheduler.

- Allocation tests enter the V5 CLI with temporary node and memory records,
  stopping before candidate computation. Queue tests intercept process calls
  and check that a failed preflight cannot rewrite the job or submit a batch.
- Retry tests check both submission records. If a later batch is rejected,
  the workflow TSV still protects the active job even when the project JSON
  was never written. Once the job finishes, the tests check that only
  candidates without valid completion records are submitted again.
- Linux also executes generated Bash entry points with a private command path.
  It records fake qstat/qsub calls, checks both ledgers and runs a spooled
  script copy up to the nmrflow command boundary. This needs Bash, flock and
  GNU coreutils. Use a temporary filesystem that permits execution and a
  temporary directory path without spaces or commas. Windows skips the Bash
  tests for single batches, split batches and recovery after rejection.
- Both mixed-error regressions must pass as ordinary tests. Submission,
  progress and lock recovery share the parser in both types of new snapshots.
  A short job number or a missing-job diagnostic without the full matching
  ID leaves the job unresolved. Exit zero with a listing diagnostic, an
  unsupported table layout or a 15-second query timeout blocks synchronization.
  Unreadable or incomplete owners block automatic and unforced unlock.
- The single-job parser accepts one C/F terminal state or a standalone,
  matching unknown/invalid job diagnostic on a failed query. A header, when
  present, must precede attributes and match the requested ID. Attributes
  use one indentation level of zero to four spaces. A tab may wrap a value.
  Eight spaces are accepted only for variable assignments after a list comma.
  Tests exercise conflicting states and folded diagnostics alongside
  UNAUTHORIZED_USER=0, error.log and recovery after a rejected batch.
  Unsupported or ambiguous replies require manual verification.

The portable Studio suite builds synthetic structures and a disposable site.
It verifies the saved project through the Python entry point, the Studio API,
and on Linux, the CLI and a bootstrap generated from this checkout. Imported
scripts are never executed. The symbolic link test skips when the OS denies
link creation.

- A complete v1 import requires every declared PDB and companion SDF.
  ZIP files can use the archive root or a single enclosing folder. The
  reader limits ZIP input to 8 MiB, expanded data to 32 MiB and each
  structure to 256 KiB. The Studio request limit also covers Base64 overhead.
- Use `experiment: null` for no peaks. With peaks, the JSON and CSV must
  agree by signal, including optional J values. An unassigned experiment
  can be paired later. A declared assignments table must cover every
  candidate and signal, with the six v1 columns and optional `ch2_lock`.
- A standalone JSON file needs explicit `config_only: true` in the Studio
  API. It supplies settings only. The CLI takes the manifest path alongside
  its data files and installs both tables during project creation.

## Studio browser round trips

The browser tests use an additional test dependency. Install it in the same
test environment. The first two commands need network access.

~~~sh
python -m pip install "playwright>=1.49,<2"
python -m playwright install --only-shell chromium
python -m unittest discover -s tests -p "test_studio_browser.py" -v
python -m unittest discover -s tests -p "test_studio_sandbox.py" -v
python -m unittest discover -s tests -p "test_studio_downloads.py" -v
python -m unittest discover -s tests -p "test_studio_oobe.py" -v
python -m unittest discover -s tests -p "test_studio_projects.py" -v
~~~

The control tests use only local HTTP and check access before side effects.
The sandbox tests open separate modelling and control listeners, exercise
active report previews in Chromium and verify session isolation. Keep browser
tracing off for authenticated requests. Both listeners use disposable data.

The [onboarding and confirmation tests](../docs/studio-projects.md) exercise
two SDF files without the WSL channel, practice data isolation, personal
preferences, conflicts and a real project freeze with inert tool fixtures.
Set `STUDIO_WIZARD_EVIDENCE` to a private directory for screenshots and selected
JSON results. Never collect network traces of an authenticated session.

The [registered report tests](../docs/studio-attachments.md) use a simulated
A/B publication. The offline example contains 45 distinct files linked from
the report. The original 10 are joined by the conformer summary and 34 static
SVG plots. Chromium clicks all 47 links, including both occurrences of each
population table. It checks the filename, media type, length and SHA-256
against the published sample and records the downloads on the
`T36_DOWNLOADS` line. The same suite checks the single-file preview notice
and confirms that embedded controls still work.

The attachment suite runs without a browser. It exercises owner and sample
boundaries, changes to files and directories, session revocation during a
read and the original directory preview allowlist. A later publication
must leave an existing report ID bound to its original version.

The import suite uses headless Chromium with a fresh context per test and a Studio
server on a random loopback port. Browser requests are restricted to that
server. The tests compare downloaded CSVs, a directory export, a ZIP, a new
project and a second import. Synthetic cases exercise merged and separate
CH2 signals, different atom numbering and locks in each candidate, editing,
shorter tables and conflicts. If Playwright is absent, unittest reports
skips. Both CI jobs install it and run the suite.

For a local replay of the same two-candidate, seven-peak fixture, set
`STUDIO_TEST_BUNDLE` to its ZIP path. Set `STUDIO_TEST_EVIDENCE` to a
new directory outside the checkout to record traces and the CSV comparison.
Keep traces private because they include input data and local paths.

Passing these checks does not validate real PBS service behavior, chemical
accuracy or the installed quantum chemistry programs.
