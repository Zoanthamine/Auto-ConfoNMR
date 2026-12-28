# Freeze a local Studio project

Run the commands from a trusted checkout with Python 3.12 and the project
dependencies. Only the Studio ZIP or the exported studio_export.json and its
adjacent data come from the sender. Choose your own site, resource observations,
output directory and planning options. Never run a workflow shipped with a ZIP.

## Preview

[Save a personal site](site-diagnostics.md) with a writable absolute work root
outside the checkout. For example, replace these paths with trusted installations.

~~~sh
python site_doctor.py quick --project-report --work-root /work --save laptop --crest /opt/crest/crest --obabel /opt/env/bin/obabel --isostat /opt/helpers/isostat
~~~

For this example, save the following as options.json. Replace the example
measurements and request with current values for the target host. Include
applicable cgroup and other limits as described in the
[planning contract](effective-plan.md). The CLI uses the supplied observations
and makes no reservation. Omitting edits keeps the exported scientific choices.
Here the edits explicitly request electronic weighting without DFT refinement.

~~~json
{
  "limits": {"affinity_cores": 8, "available_bytes": 33285996544, "reserve_bytes": 4294967296},
  "request": {"cores": 4, "memory_bytes": 12884901888, "orca_maxcore_mb": 2048},
  "edits": {"task_preset": "conformers_only", "modules": {"conformer_weight": "gfn2_energy"}}
}
~~~

~~~sh
python -B local_project.py preview --site laptop --export case.zip --options options.json
~~~

Review the effective config, changes, budget and plan_id. The host selects
dependencies from the resulting modules. Site checks can run isolated Python
imports and, for refinement on Linux, loader and MPI diagnostics. A blocked
site stops creation. An unverified result means the programs have not proved
they can perform this calculation. Preview, creation and verification do not
start a calculation, create an execution permit or contact PBS.

## Create and check

Choose a new directory inside the selected work root. Replace PLAN_ID with
the reviewed value. Include `--accept-changes` only after approving scientific
changes and `--accept-concurrency` only after approving concurrent groups.
The flags belong on the command line. Refresh changed observations and review
a fresh preview when the input, request, effective settings or site changes.

~~~sh
python -B local_project.py create /work/trial --site laptop --export case.zip --options options.json --plan-id PLAN_ID --accept-changes
python -B local_project.py check /work/trial --site laptop
~~~

| File | What to check |
| --- | --- |
| plan.json | Approved settings, candidate input digests, provenance, differences and budget |
| job.json and project.ini | V5 job with trusted tools and a read-only INI representation |
| 计算方案.md, 模块选择.json and 参数预览/ | Effective methods, parameters and input templates for enabled stages |
| 程序版本SHA256.json and local-freeze.json | Runtime inventory, final location, site and tool identity, frozen files and freeze_id |

Use the same trusted installation and site for checks. Personal budget defaults
can change without rewriting the snapshot. Moving it, replacing a tool or
changing the checked files requires investigation and a fresh project. The
receipt records consistency and carries no authority to execute. Keep receipts
and private paths local. Runtime files are copied from an explicit list.
Creation requires exclusive directory rename on the target volume. An abrupt
process kill can leave a private temporary sibling. Never use it as a project.

The existing [PBS preparation and site check](pbs-site-check.md) is separate.
It requires an explicit cluster configuration. Local execution is unavailable.
