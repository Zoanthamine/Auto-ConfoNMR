# Verifying and retrying managed candidates

These are internal host interfaces for isolated validation on trusted local
storage. Keep the installation, site, project and ledger under one user's
control. Evidence includes local paths. Keep the ledger and logs private.

## Three separate decisions

1. The [Linux guardian](managed-linux.md) records the V5 child's return code
   and proof that the entire unit exited. Resource charges end there. The
   process outcome `verifying` remains part of its immutable history.
2. A fresh call to `managed_recovery.assess(ledger, run_id, site=site)` checks
   the site, the frozen project and every current candidate in that project.
   Use a trusted site. Verification repeats installation probes and reads the
   candidate files. It never dispatches a calculation or repairs a receipt.
3. A project is ready for a future publication check only when the result is
   `succeeded`. Reverify at the point of use. A report has separate inputs
   and integrity requirements. No automatic publication or web endpoint is
   included here.

The result lists `verified` and `retryable` candidate IDs. Each submitted
candidate in `candidates` includes its run, attempt and control version.
Inspect `reason` on failure and `evidence` on success. Status and history
remain available separately through `managed_jobs` even if site verification
fails. A concurrent control transition can invalidate a read. Query again.

| Project state | Meaning |
| --- | --- |
| `incomplete` | Some members are still active, queued or unsubmitted. |
| `succeeded` | The entire frozen set has passed verification. |
| `partial_failure` | At least one member succeeded and other terminal members failed or were cancelled. |
| `failed`, `cancelled` | No success among terminal members. An entirely cancelled set is distinguished. |
| `blocked` | An unknown or invalid attempt needs investigation. The project offers no retries. |

## One explicit retry

For example, after A succeeds and B fails, a trusted host can inspect the
result and show B's failure reason. After the user explicitly requests that
retry, submit the exact selection and a fresh key for that intent.

~~~python
from managed_recovery import assess, retry

review = assess(ledger, run_id, site=site)
b = review["candidates"]["B"]
# Retain the displayed IDs, version, freeze ID and key across a lost response.
new_attempt = retry(ledger, site=site, key=request_key,
                    freeze_id=review["freeze_id"], run_id=b["run_id"],
                    candidate="B", attempt_id=b["attempt_id"], version=b["version"])
~~~

The call only queues B. It returns the new attempt ID in the same run.
Normal launch, reservation and single-use permit checks still apply.
An exact replay returns that ID even after another retry. Reusing the key
with another selection conflicts. The admission key cannot double as a retry
key. `ledger.lookup(project, request_key)` recovers the original run.

The authorized child must have entered a new directory and recorded the
artifact inventory digest in the private ledger. A nonzero return, matching
exit event, complete reaping and matching unfinished V5 identity are required
for quarantine. A cancelled, uncertain, unsealed or altered result remains
read-only. A failed verification after a zero return cannot be retried this way.

Recovery takes a per-project lock shared with admission, repeats verification of successful peers,
then takes a fresh V5 directory gate and the existing kernel lock for B. The
failed directory and its lock move together into a private
`过程文件/.failed-<previous-attempt>/` directory with `inventory.json`. The
archive is checked against the original digest after the moves. Recovery
rechecks successful peers' inventories before committing. Other queued or
running peers can advance independently. The new attempt starts with empty
output and scratch. It never reuses partial stages.
The database transaction retires the old claim, adds the new one
and records the key, event and inventory reference. A filesystem move and
a SQLite commit cannot be atomic together. After interruption, check the
request key first. Preserve partial archives and guards for inspection.
No automatic restoration, deletion or force unlock is provided.

## Evidence and compatibility

The scientific reader binds actual input bytes, sibling SDF, resolved paths,
calculation configuration, resources, state and the manifest digest. It
reconstructs the expected sampling or external XYZ branch, selection, ORCA
inputs and outputs, DFT clustering, Shermo weights and selected properties.
An external XYZ test fixture does not grant local project admission.

Refinement evidence includes `accounting.stages`. Each stage records the
entering count, retained count and excluded frame IDs. A frame that succeeds
on a second optimization attempt counts once. The energy window precedes
the frame limit. Property coverage is conditional on the frequency-qualified
population. Its selected weights are separately normalized. Quick-screen
weights use electronic energies only.

V5's native additive method rule still governs V5 extensions. New methods
require their own completed receipts. A frozen local job cannot be changed
through retry. The legacy PBS reader keeps its original semantics. Historical
output without private attempt evidence cannot become a managed success.

## Storage upgrade

Fresh [ledgers](local-ledger.md) start at version 3. Opening an existing
database does not upgrade it. Stop older writers and drain all queued and
active work before calling `managed_jobs.upgrade(ledger)`. Preserve a consistent
backup of the private directory first. The upgrade checks the existing schema
and keeps the pool, event sequences, attempt IDs and foreign keys. A v1 store
with outstanding work can extend only to v2. A v2 store with outstanding or
uncertain attempts refuses the v3 rebuild. Never clear claims to force it.
Older binaries cannot open v3. Keep a compatible reader for history and
cancellation if disabling new admissions or retries.
