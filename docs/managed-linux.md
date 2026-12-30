# Managed Linux candidate execution

The trusted host uses this internal API for Linux execution. Ordinary Studio
cannot request arbitrary commands, select PIDs, force unlocks or enable
automatic retries. Review the [job policy](studio-runs.md) before use.

The 2-butanol case at `ff119142` passed T41 for structure-to-report execution,
T42 for delivery recovery without recalculation and T44 for fixed-ensemble
refinement on native Ubuntu 26.04.1 LTS in VMware and on Windows 11 with
WSL2 Ubuntu 22.04.5 LTS. These were prediction-only runs. The case does
not certify a new host or change a site's `unverified` status.

## What runs

Use Python 3.12 on Linux with a private local filesystem, procfs, cgroup v2,
child subreapers and pidfds. The host installation and personal site must be
trusted. Keep tools and approved projects private and stable during execution.
Each attempt has its own session, a guardian and at most one V5 invocation.
The guardian opens the same [user ledger](local-ledger.md) as other projects.
Its working directory, stdin and log are independent of the submitting terminal.
The Python worker imports the installation in isolated mode. It uses the
approved frozen resources and calls the V5 run path with exactly one candidate.
PBS environment variables are removed. The ordinary CLI and PBS checks remain
in force outside this scope.

| Internal operation | Meaning |
| --- | --- |
| `managed_jobs.upgrade(ledger)` | Explicit transactional upgrade. Fresh stores start at v3. Follow the [drain and migration requirements](candidate-recovery.md) before changing an existing ledger. |
| `managed_host.launch(ledger, run_id, site=…, output_bytes=…, scratch_bytes=…)` | Watch queued attempts from a previously admitted request. Both byte estimates are positive per-candidate inputs supplied by the trusted host. Returned guardian handles are local diagnostics only. |
| `managed_jobs.status(ledger, run_id)` | Query each candidate and its control version. A stale heartbeat is a display condition. |
| `managed_jobs.history(ledger, run_id, after=…)` | Read transitions, identities, accepted and late messages and receipts in cursor order. Private records may contain local paths. |
| `managed_jobs.cancel(ledger, run_id=…, candidate=…, attempt_id=…, version=…)` | Request cancellation using the exact subject and version from status. Conflicts require fresh observation. |
| `managed_jobs.reconcile(ledger, run_id)` | Mark unconfirmed consumed units uncertain. This operation cannot grant authority, terminate a process or release a charge. |
| `managed_views.refresh(ledger, run_id)` | Serialize a full-project snapshot in the private store. Counts come from accepted events. The stage uses V5 progress labels. |
| `managed_views.read(ledger, run_id)` | Read the last complete snapshot, possibly stale. Use refresh on reconnect and during monitoring. |

A new connection opens `Ledger()` and looks up the request. Do not call
`supervise()` to poll. Explicit takeover fences the old generation, including
running peers. It deliberately preserves uncertain reservations. Missing or
unreadable evidence requires investigation. No background action recreates a
lost guardian, removes a stale candidate directory or reclaims its guard.

## Accounting and cancellation

The host rechecks affinity, CPU quotas, MemAvailable, cgroup memory headroom,
site and pool ceilings, and available bytes on the project and scratch volumes.
A read-only check can reject a full pool before expensive site probes. The
authoritative decision is still the ledger transaction after verification.
Unattributed memory gets no usage credit. Volume accounting combines roles
on the same Linux filesystem device. It cannot infer shared thin pools across
devices or certify Windows host or VHDX headroom. The estimates do not impose
kernel resource limits. Only a rolled-back capacity check may wait and retry
before consumption. After consumption entry can occur zero or one time.

Before consumption, cancellation revokes any permit in the same transaction
that records no start. After consumption, the request sets an intent. A
cancelled attempt cannot authorize a later tool start. A tool already cleared
to start can race cancellation. Only the original guardian sends signals.
It pins a direct child, checks ownership and generation again, requests TERM,
then rechecks before escalation. It adopts orphan descendants even if they
leave the original process group. An empty proc listing is never exit proof.

The guardian waits for the main status and kernel ECHILD across the entire
unit before releasing the charge. A receipt distinguishes spawning the Python
child from authorizing the V5 entry. It records the main return code, reaped
processes and signals. A natural exit that wins the race before intervention
retains its result. A zero return after V5 authorization means **verifying**.
Only [candidate evidence checks](candidate-recovery.md) can establish scientific success. A failed or
cancelled candidate does not permit automatic reuse of the directory.

The process model assumes ordinary local descendants and a dedicated guardian
without unrelated children. Work delegated to an external daemon or another
host is outside the ownership proof. A site tool can change between file
verification and execution. Close that gap operationally with a trusted,
stable installation. A fresh snapshot must be created after changes to
reviewed workflow sources. Preserve older ledgers and project evidence.

## Isolated regression suite

~~~sh
python -B -m unittest discover -s tests -p "test_managed*.py" -v
~~~

The Linux suite uses private temporary ledgers, bounded process trees and
software doubles. Windows runs the portable contracts and skips Linux-only
cases. No installation or calculation is requested by this test command.
