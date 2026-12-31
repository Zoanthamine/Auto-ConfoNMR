# PBS site check for maintainers

Offline tests simulate the scheduler. Use this procedure on an authorized Linux
site to check the reviewed revision against your own PBS installation. Stop at
the static check if you only want to inspect project creation.

## Verify the revision

In a trusted clone, set `PR` to the upstream PR number, `HEAD_SHA` to its full
reviewed head commit and `SRC` to a **new** private worktree path. Confirm that
`upstream` is the intended project. Run these commands one at a time and stop
on any failure. Review the changes before adding private settings or running code.

~~~bash
umask 077
git remote get-url upstream
git fetch --no-tags upstream "refs/pull/$PR/head"
test "$(git rev-parse FETCH_HEAD)" = "$HEAD_SHA"
git worktree add --detach "$SRC" "$HEAD_SHA"
cd "$SRC"
git rev-parse HEAD
~~~

Follow the [installation instructions](../README.en.md#installation). Use your
own trusted Python 3.12 and site configuration in `config/cluster.json`. Keep
that file private. This procedure checks the `pub_cpu` queue and a single node
with `nodes=1:ppn={cores}` or `select=1:ncpus={cores}`, without extra resource
or queue switches. Stop if the site requires a different policy.

## Prepare and inspect without submitting

Set `PY` to the absolute Python path from your site configuration. Choose a
small, non-confidential neutral singlet with explicit hydrogens in a 3D SDF
(`SDF`). Use a fresh absolute project path (`PROJECT`) on shared storage,
outside the checkout, without spaces, commas or line breaks.
The default publication mode requires exclusive directory rename on Linux
(`renameat2` with `RENAME_NOREPLACE`) and executing the frozen isostat helper.
If the filesystem rejects publication, stop and check the site requirements.

### Optional settings for a Linux Torque installation

These independent options belong in the private site configuration. Existing
sites keep the default behavior. Use a new project after changing either option.

* For a routed `pub_cpu` queue, add `"torque_execution_queues": ["worker_a", "worker_b"]`
  inside `scheduler`, using the actual execution queues approved by the site.
  Verify that `qstat -f -1 JOB` works on the login and worker nodes. A routed
  record must also have one unambiguous `PBS_O_QUEUE=pub_cpu` inside
  `Variable_List`. The desktop inspection and project gateways both discard
  inherited `PBS_SERVER`. Set `server` explicitly in the private registration
  for a specific service. Omitting it selects the PBS client default. For
  standalone CLI use, set the same value in the login environment. The submitter
  passes that binding to the worker. Keep the normal queue and resource rules.
  Once completed jobs have left the queue, this Torque mode also recognizes
  status 153 with empty stdout and only `qstat: Unknown Job Id Error <full-id>`
  on stderr, for the exact queried identifier. An active listing still blocks
  the guard. A missing record does not establish success. Retain the matched
  terminal record, worker exit status and report evidence at the site.
* For a private shared volume without exclusive directory rename, set the
  top-level key `"pbs_publication": "private_reserved"` only if the volume
  supports exclusive mkdir and hard links. Use an existing private parent
  directory owned by your account (mode 0700). The CLI freezes a sibling
  first, reserves the project name, then transfers files without replacement.
  During transfer the directory can be visible. PBS entry points reject a
  `.pbs-publishing` marker. If interrupted, keep the incomplete directory for
  inspection and choose a fresh name. Never delete the marker to enable use.
  The desktop and simulated wizard retain their original publication paths.

### Static snapshot

~~~bash
"$PY" -B cluster_config.py check
CONFONMR_PYTHON="$PY" bash 00_new_project.sh "$PROJECT" --inputs "$SDF" \
  --task-preset conformers_only --conformer-weight gfn2_energy \
  --sampling-engine crest_gfn2_quick --no-openconf
"$PY" -I -B tests/check_pbs_site.py "$PROJECT"
~~~

Run the last command from the **trusted checkout** immediately after creation,
before changing settings or running anything in the project. It reads files
only. It never imports the project's workflow, runs shell scripts or contacts
PBS. Expect exit 0 and `PASS PBS snapshot`. On failure, stop at the named stage.

| Stage | Check privately |
| --- | --- |
| project | The final directory exists and the path is usable by the submission helper. |
| manifest | The workflow inventory matches the reviewed runtime files and generated site artifacts. Every entry of `程序版本SHA256.json` matches the corresponding file. |
| PBS script | The rendered script matches the template. Its `WORKFLOW_HOME` names the final workflow even when PBS copies the script elsewhere. |
| site | Frozen settings, isostat, runtime exports and all four scripts match this installation. |
| job | V5 settings, site software and INI agree for one SDF with neutral singlet settings, quick GFN2 sampling, electronic weights and OpenConf disabled. |
| scheduler arguments | Queue, resource expansion and wall time pass the static checks. Review account flags privately. |

This checks consistency of a fresh project you created yourself. It cannot
establish trust in a third-party project, confirm a live allocation or validate
scientific results.

## Optional single job on the real queue

Only proceed with separate site approval, software entitlements and available
quota. This workload runs real CREST sampling and electronic weighting. Review
`job.json`, `project.ini` and `计算方案.md` first. A single candidate still requests
the configured cores and wall time. Check that the node can supply the requested
memory plus **more than 4 GiB** of headroom. Stop if the budget is unsuitable.

1. In your own project, run `"$PY" -B workflow/nmrflow.py check job.json` in the
   approved site environment. Resolve any missing programs or inputs first.
2. If approved, manually run `bash 01_submit.sh` **once**. Compare the job ID in
   `workflow/submissions.tsv` with `提交记录.json` and your scheduler. If a
   receipt is missing or the queue is unreachable, reconcile with the operator
   before any retry.
3. Inspect `bash 02_status.sh` and the site accounting record. Verify one job,
   the intended queue, one node, sufficient slots and the expected wall time.
   Check `运行日志/run_*.log` for a successful preflight, the correct project
   after spooling and exit 0. Check the candidate's `conformers.json` under
   `过程文件` for electronic weights. This case does not exercise DFT refinement.

## Separate one-conformer NMR check

Only after the quick test and a separate resource and software review, create a
new project for a single explicit-H neutral singlet SDF. Use the same sampling
engine, disable OpenConf and choose `--task-preset economy_nmr --cap 1 --solvent chloroform`
in place of the conformer-only preset and electronic weighting. Use the site's
trusted source tree to check it with
`"$PY" -IB tests/check_pbs_site.py --single-fast "$PROJECT"`.
The default check continues to reject DFT work. The alternate check requires
one capped refinement, gas-phase B97-3c, ALPB chloroform sampling, NMR_fast only,
and no additional ECD, coupling, ANN or DP5 stages. Review the actual generated
decks, software, memory and wall time separately. One selected geometry still
needs multiple ORCA invocations. Neither static check submits work.

## Share a redacted result

Report the reviewed commit, Linux and Python versions, PBS family/version,
static status, optional job outcome (or **not run**) and first failing stage.
Keep IDs, accounts, hostnames, paths, commands containing private arguments,
site files, structures, logs and the full project on site.
