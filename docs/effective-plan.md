# Preview an effective plan

Use this Python API to review a Studio v1 export for new sampling. The
preview and confirmation functions read local data and return JSON-compatible
dictionaries. Neither creates a project, reserves a slot, runs a probe or
starts a calculation. The Studio UI and existing PBS entry points remain
independent. Historical XYZ ensembles are outside this interface.

## Review one snapshot

Use a complete snapshot returned by `portable_archive.read_zip(raw_bytes)`
or `read_directory(path_to_studio_export_json)`. The P01 reader ignores
bundled scripts. Supply a current [site check](site-diagnostics.md) fingerprint
and measured limits separately, from a trusted caller. Match the site check
to the effective task, including changed modules. A fingerprint identifies
observations. It grants no permission and cannot prove the site is ready.

~~~python
from effective_plan import preview_plan, confirm_plan
from portable_archive import read_zip

GiB = 2**30
# Example observations for a two-candidate export. Replace with local facts.
limits = dict(affinity_cores=8, available_bytes=31 * GiB, reserve_bytes=4 * GiB)
request = dict(cores=4, memory_bytes=12 * GiB, orca_maxcore_mb=2048)
facts = dict(limits=limits, request=request, site_fingerprint=site_report["fingerprint"])
plan = preview_plan(read_zip(raw_bytes), **facts)
print(plan["budget"], plan["config"], plan["sampling"], plan["changes"])
~~~

Each resource quantity is an integer. Set optional limits only when applicable.
A measured zero blocks a request. `reserve_bytes` can be zero.

| Quantity | Interpretation |
| --- | --- |
| Effective cores | Minimum of CPU affinity, optional `site_cores` and whole cores from `quota_millicores` rounded down |
| Memory ceiling | Minimum of `available_bytes`, optional `cgroup_remaining_bytes`, `site_memory_bytes` and `host_available_bytes` |
| Allocatable memory | Ceiling minus `reserve_bytes` once, before assigning any new groups |
| Candidate group | `cores` processes and `memory_bytes` for the entire group, including overhead |
| MaxCore | Configured MB **per process**. The V5 check requires cores × MaxCore < 0.85 × 1024 × memory_gb. Individual decks can use less. |
| Concurrent groups | Smaller whole quotient of cores and allocatable memory per group. `request["concurrent"]` defaults to 1 and cannot exceed either capacity or candidate count. |

The example leaves 27 GiB. Both limits allow two simultaneous groups. Two
groups use 8 cores and 24 GiB. At 6 cores or a 20 GiB ceiling only one fits.
The API uses bytes. One GB is 10⁹ bytes and one GiB is 2³⁰ bytes. V5's
historical `memory_gb` uses integer GiB for this check. The preview rejects
non-integral GiB instead of rounding. No PBS units or limits change.
Live availability and competing reservations still need a dispatch-time check.

## Read the proposed changes

Use `edits` for explicit Studio option overrides, including partial `modules`
and `module_analysis` mappings. The input charge comes from the validated
structures. Additional sampling controls are `sampling_tier`,
`sampling_gfn2_max_frames`, `sampling_ewin`, `sampling_crest_quick` and
`sampling_auto_fallback`. Keep plot or language preferences in
`report_preferences`. Use JSON objects with string keys and finite values.

- `normalization` explains a label, alias or explicit default. For example,
  `custom` can resolve to `full_evidence` with identical methods and modules.
- `science` requires review. Pyridine keeps CPCM for NMR but replaces ALPB
  sampling with gas sampling. `recommend_polyol=True` models the Studio
  recommendation, which can replace J and ECD selections. A direct
  `edits={"hbond_profile": "polyol"}` keeps the other module selections.
  `append_methods=["NMR_ctrl"]` applies V5's additive method rules.
  Only the registered V5 calibration is valid. Inspect `calibration_sources`
  for solvent transfers.
- `report` covers analysis settings. V5 can reuse its calculation configuration
  when only the report changes.

Automatic sampling shows both possible tiers. GFF uses different quick
flags for rigid and flexible molecules. Direct and fallback GFN2 searches
default to quick in both tiers. A budget label can change tier selection
when no reference graph is available, even with the same frame cap.

## Confirm against current data

Read the export again and obtain the current site and budget facts. Pass the
same proposed edits. Collect separate decisions for scientific changes and
more than one simultaneous candidate. Each decision must apply to the
displayed plan ID. The following names represent caller-supplied values.

~~~python
confirmed = confirm_plan(
    plan["plan_id"], read_zip(current_bytes), **current_facts,
    accept_changes=reviewer_accepted_changes,
    accept_concurrency=reviewer_accepted_parallel_groups,
)
~~~

An invalid, stale or unconfirmed plan raises `ValueError`. Review a fresh
preview if anything changed. The result is rebuilt from the current data.
A caller cannot authorize changes by editing a returned dictionary.

| Identifier | Scope |
| --- | --- |
| `science_id` | Ordered structures and coordinates, effective settings, templates, method registry and resolved calibration values. Useful for comparison only. |
| `v5_config_id` | Projection from `nmrflow.calculation_config`. Includes per-group resources and distinguishes implicit and explicit quick flags. Resume still requires the frozen paths, files and native candidate identity. |
| `plan_id` | Versioned confirmation of the entire preview, including per-file SHA-256, site fingerprint, resource snapshot, changes and report preferences. |

Per-file hashes cover the UTF-8 data restored by the portable reader after
BOM removal, including companion PDBs, SDFs and experiment tables. ZIP
compression and ignored scripts are outside that snapshot. Treat previews
and input fingerprints as private. Keep plan metadata out of `job.json`.
