# V5 offline regression tests

From the repository root, use Python 3.12 with assertions enabled.

~~~sh
python -m pip install -r requirements.txt scipy
python tests/run_offline.py
python -m unittest discover -s tests -p "test_pbs*.py" -v
~~~

The installation step needs a package source. Both test commands run offline.
The first runs all four README examples as separate processes, then checks the
exported, explicitly simulated report. To keep that report, pass
`--report ../my-new-demo` to the first test command. Use a new path outside
the checkout. Do not use `-O` or `PYTHONOPTIMIZE`.
Review logs and saved reports for local paths and hostnames before sharing.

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
- Two **expected failures** describe a known ambiguity when qstat reports both
  an unknown job and a connection failure. The desired behavior is to block
  resubmission and keep the runtime state unknown. Repair each parser in a
  separate production change and remove its decorator when the assertion
  holds. An unexpected success fails the suite.

Passing these checks does not validate real PBS service behavior, chemical
accuracy, the browser UI or the installed quantum chemistry programs.
