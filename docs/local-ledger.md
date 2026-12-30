# Local job ledger

This host-side API still supports isolated state transition tests.
The [managed Linux host](managed-linux.md) adds a separate internal execution
path. Neither interface exposes a web route. V5 candidate locks and PBS
records remain separate. To exercise the ledger on Python 3.12, run

~~~sh
python -B -m unittest discover -s tests -p "test_ledger*.py" -v
~~~

## Durable request identity

A trusted local caller supplies a site, a project, the freeze ID approved for
that project, a request key and a nonempty list of distinct candidate IDs.
Admission accepts only compute. A hash from an imported folder supplies no
authority. The host repeats the [frozen project check](local-project.md),
checks the exact bytes of the plan and job and rebuilds the [budget](effective-plan.md)
from the V5 configuration. Run IDs and permissions stay out of the calculation configuration.

| Operation | Durable effect |
| --- | --- |
| `Ledger.initialize(limits, max_groups=1)` | Explicit first use only. Create a private pool with fixed user ceilings across all projects. |
| `Ledger.backup()` | Write a consistent private copy and receipt under a new backup directory. Keep the active database in place. |
| `Ledger()` | Open the existing database without a takeover or implicit creation. |
| `admit(project, site=…, freeze_id=…, key=…, candidates=…)` | Commit one run and a queued attempt per candidate. Return the run ID only after commit. |
| `lookup(project, key)` | Recover the run ID by canonical project root and key, even when the site is offline. |
| `attempts(run_id)`, `reservations()`, `events(after=…, run_id=…)` | Read current states, all active charges or ordered events. Each event has a sequence number and UTC timestamp. |
| `supervise()` | Explicitly take over supervision. Fence the old generation and mark all previously active attempts uncertain. |

Supply the canonical project root at admission. Ancestor directory aliases
are rejected so offline lookup never needs the original filesystem. An exact
replay looks up the accepted ID without another site probe. Each new
reservation, grant and permit consumption verifies the project again.
The user database binds one canonical project root to one snapshot. Within
that scope, reordering a batch preserves its identity. The same key and
content return the original ID. A changed intent or batch under the same key
raises Conflict. A second request claiming even one existing candidate rolls
back completely. Claims persist after exit. Only [explicit recovery](candidate-recovery.md)
can replace the current attempt for a failed candidate. Event history includes
all attempts. Admission and retry keys share one namespace per project.

## Accounting

Queueing holds candidate identity only. Each reservation charges one group.
The project concurrency limit spans separate runs. One SQLite write transaction
checks the proposed reservation alongside all previous ones, including uncertain
attempts. The initialization limits use the planning fields with fixed ceilings.
The supervisor supplies fresh observations for reservation, grant and consumption.

- `observation["limits"]` uses the P04 resource fields. Apply the strictest
  CPU and site limits and retain the largest safety reserve once. An old plan's
  free memory observation is not the pool size.
- `observation["used"]` optionally maps each live memory field to a mapping
  from attempt ID to bytes already reflected in that measurement. Credit only
  the matching layer of a known consumed attempt, capped at its reservation.
  Without evidence the full reservation counts. Static ceilings never grow.
- `reserve(..., costs=…)` accepts storage roles mapped to (physical volume ID,
  bytes). Combine scratch, backing and output charges on the same volume.
  `observation["free"]` supplies available bytes per charged volume. An empty
  cost mapping represents a simulation without disk demand.

The default is one group across all projects. Older pools without a stored
group limit also admit one group at a time. Existing reservations stay charged.
Only a trusted host provisioning a new pool can explicitly raise this limit.
For example, with `max_groups=2`, 8 cores and 31 GiB with a 4 GiB reserve allow
two groups of 4 cores and 12 GiB if live checks agree. A second project shares those slots. If the first
group has already used 6 GiB reflected in current available memory, a second
reservation needs at least 22 GiB available, including the reserve.
The simulation supplies these measurements as test inputs. The managed host
samples Linux resources and checks process ownership outside this module.

## Migration and rollback

Stop admission and delivery writes. Keep the original user, private directory,
site policy and a tool that understands v3. Take a backup and verify the digest,
owner, instance, schema and last event in `receipt.json` against `history.sqlite3`.
Discard any incomplete copy without a valid receipt. Rehearse the upgrade on a
separate, inactive copy. Never replace the live database or run a second supervisor
against the backup. A v1 run without exit evidence can advance only to v2.
Active or uncertain v2 attempts prevent the v3 migration until exits are proved.
Keep reservations during recovery. Opening a v3 database with an old binary
is unsupported. Use compatible tools for history and authorized cancellation
with submission, retry and publication disabled.

## Permit and crash boundaries

The supervisor calls reserve, register, grant and simulate, in that order.
A worker identity includes owner, instance, boot ID, PID, start ticks, process
group and managed unit. Grant commits a single permit. Only a matching worker
that successfully commits consumption reaches the fixed simulation boundary.
The consumer checks its generation again immediately before entry. This
check and the call are separate operations. A takeover can race a call,
so recovery retains the charge and never dispatches it again. The call
runs outside the transaction. A normal simulated exit frees the
resource charge. It makes no assertion about scientific results.

| Last proven state | Recovery after explicit takeover |
| --- | --- |
| queued | The attempt can be reserved. No resource charge yet. |
| reserved, registered or permitted | Preserve the reservation. Block dispatch until reconciled. |
| consumed | The entry may have been called zero or one time. Keep the charge and never replay. |
| exited | Preserve attempt and event history. No active charge. |

A lost response is resolved by lookup. Do not initialize another database,
clear active rows or infer a process exit from elapsed time. A missing,
incompatible or unconfirmed database stops dispatch. SQLite uses independent
connections, immediate writer transactions, full synchronization and foreign
keys. Expensive project checks and external probes run outside write locks.

The fixed Linux location is `.local/state/Auto-ConfoNMR/ledger-v1` under the
account's home directory. Use a private local filesystem. Network, PBS shared
and Windows-mounted directories are unsuitable. Keep the directory and its
instance marker together. Windows tests replace the location with an isolated
fixture. They do not enable a Windows production ledger.
If first use is interrupted after directory creation, preserve the directory
and investigate the failed setup before taking any recovery action.
