# AutoConfoNMR V5.0.0-rc2

[简体中文](README.md) · **English** · [MIT License](LICENSE)

Predict solution spectra for one structure or compare candidate structures against experimental data. Web Studio connects numbered 2D structures to 3D conformers, peak assignments and calculation settings. The offline report combines ¹³C and ¹H chemical shifts, proton–proton coupling constants (JHH), nuclear Overhauser effect (NOE) distances and electronic circular dichroism (ECD).

|Available data|Where to start|
|---|---|
|Structures only|Predict spectra and inspect conformer populations. Once you have experimental data and assignments, rerun the comparison using the existing calculations.|
|One candidate with assigned shifts|Read the primary model, conclusion and local outliers in [StereoCheck v0.3](#stereocheck-v03).|
|Several candidates for the same spectrum|Check assignments and population coverage for each candidate, then compare [DP4+ and STS rankings](#diagnostic-report). Review each structure separately with StereoCheck. A relative winner may still fit poorly.|

**What changed in V5?** ORCA 7 now handles shielding and coupling calculations as well as geometry, frequencies, single points and ECD. On a 150-molecule shielding benchmark, the accurate method used 40.2% fewer core-hours than Gaussian 16 mPW1PW91/6-311+G(d,p). Carbon MAE remained at 1.459 ppm and proton MAE improved from 0.100 to 0.095 ppm. Wall time increased with the smaller core allocation.

[Studio](#web-studio) · [Methods](#choosing-an-nmr-method) · [Install](#installation) · [Create a project](#creating-a-project) · [Submit](#submission-and-recovery) · [Experimental data](#experimental-data) · [Read the report](#diagnostic-report) · [StereoCheck](#stereocheck-v03) · [Conformers](#conformer-search-and-populations) · [Benchmarks](#shielding-benchmark) · [Calibration](#calibration-and-scoring) · [Licenses](#references-and-licenses)

[Compute core guide and two offline exercises (Chinese)](docs/compute-core-guide.zh-CN.md) · [Development scope, pending checks and reviewers](docs/development-scope.md)

> **Choose an entry point.** Ordinary Web Studio supports modeling, export and report previews. It cannot start calculations. The trusted desktop defaults to no new submissions, no delivery writes and no registered ensemble sources. Existing PBS sites retain manual project creation and submission. Keep each project's workflow snapshot. V4 Slurm and local execution commands do not apply here.

**Historical calculation example.** The 2-butanol case at `ff119142` passed three checks on both native Ubuntu 26.04.1 LTS in VMware and Windows 11 with WSL2 Ubuntu 22.04.5 LTS. T41 ran from structure to prediction report. T42 verified report reissue and delivery recovery without recalculation. After a WSL transfer interruption only the missing file was fetched. T44 refined a [complete GFN2 ensemble](docs/verified-ensemble.md) without resampling. Both runs were prediction-only, with no experimental ranking. One of the 56 weighted shifts in native T44 differed by 0.0001 ppm. This observation applies only to that case.

The results cover those versions, inputs and environments. A lightweight site check can still report `unverified`. A trusted source desktop can opt into [live read-only PBS checks](docs/pbs-readonly.md). Sites with a separate approval can enable [single-candidate creation, resource review and confirmed submission](docs/pbs-project.md). The [full wizard rehearsal](docs/pbs-wizard.md) still uses isolated simulations.

## Web Studio

1. Enter SMILES or load MOL, SDF or PDB input. Verify connectivity, charge, stereocenters and double bonds. Select individual centers, linked bridgeheads or E/Z alternatives for enumeration. Import constitutional isomers separately.
2. Review numbered structures and the C↔H map. Check equivalent methyl protons and distinguishable methylene protons. Paste NMR text or load a peak CSV, then verify each parsed value. You can also add experimental data after calculation.
3. Choose a conformer budget and a task preset. Export the complete portable ZIP for transfer or create a project directly in a configured environment. Opening Studio never submits a job.
4. In the report viewer, compare conformer coverage and method rankings before inspecting individual residuals. One candidate is enough for prediction and error analysis. Relative rankings require competing candidates.

### V5A_fus walkthrough

These screenshots show the local Studio using the normalized **fus_01** and **fus_02** structures. Both have formula C₁₃H₁₆O₅ but differ in connectivity. Check the atom labels on each candidate independently. Transfer assignments only where the correspondence is supported.

![Numbered structures of the two imported fus candidates](docs/images/fus-candidates-en.png)

Select **Both NMR methods + JHH_fast + ECD**. Leave the optional control unchecked. This example uses chloroform for NMR and ECD, two ECD functionals and 50 excited states. Switch languages in the header without changing the calculation.

![Studio with both production NMR methods, JHH, NOE and ECD selected](docs/images/fus-methods-en.png)

## Choosing an NMR method

V4.7 used Gaussian 16 for DP4+ shielding and a separate ωB97X-D/6-31G(d) calculation for STS. V5 feeds **one set of shieldings per method** to both analyses. The standard workflow requires no Gaussian installation, formchk or Excel macros.

|Method|ORCA 7 GIAO shielding level|When to use it|
|---|---|---|
|`NMR_fast`|PBE0/pcSseg-1, CPCM|Routine screening or an economical first pass|
|`NMR_acc`|PBE0/pcSseg-2, CPCM|Routine refinement with the larger shielding basis|
|`NMR_ctrl`|revTPSS/pcSseg-1, CPCM, DEFGRID3|Calibrated reserve method for a functional sensitivity check. Off by default.|

**The supplementary NMR calculations for this project's subsequent papers used fast and acc only.** All three methods use RIJCOSX, AutoAux, SmartSCF and NoUseSym. Each uses its own references and error distributions. When rankings disagree, review assignments, conformers and solvent transfer first.

Earlier project trials did not show consistent discrimination from ANN-PRA or DP5. ANN-PRA lacks network weights trained and validated for these ORCA features. The DP5 local error model has not been validated for these settings either. Both are disabled. [StereoCheck v0.3](#stereocheck-v03) reports an anomaly score. It does not estimate ANN-PRA or DP5 probabilities.

## Installation

For restricted downloads, open **Downloads and offline setup** in the desktop wizard. To move preferences to another machine, use **Transfer settings** in the workbench. See [source choices, migration and recovery](docs/desktop-preferences.md#english).

### Internal desktop installation and rollback

This repository provides source code. Unsigned `INTERNAL-TEST` installers are restricted to authorized, isolated development. Production trials, software downloads and public packaging remain disabled. If you have an internal installer, compare its full SHA-256 with an independently trusted record. The next section covers running ordinary Web Studio from source.

| Platform | Entry point and limits |
| --- | --- |
| [Windows 11 x64](packaging/windows/README.md) | Run the EXE as the current user. Modelling needs no system Python or WSL. For computation, select WSL2 Ubuntu 22.04 separately |
| [Ubuntu 22.04 x86-64](packaging/ubuntu/README.md) | Open the deb with the graphical package manager, then confirm the personal installation from the menu. Development replay uses isolated directories under WSL2 on the same machine. Native clean installation remains unverified |
| [Computation and reports](tests/first-report.md) | Synthetic tools exercise screening, upgrade and direct refinement. Live sites, real paired samples and new calculations require separate permission |

[Setup and maintenance](packaging/README.md) defaults to modelling only. Confirm desktop installation, compute setup, trial runs, project creation, submission and delivery separately. Screening needs no ORCA. To [upgrade a quick screen](docs/verified-ensemble.md), select the completed local screening project's `job.json` in its original location or a verified complete GFN2 JSON file. Refinement needs an existing licensed installation or an authorized user-supplied ORCA archive and matching MPI. The application never downloads or distributes ORCA.

Check running jobs, close the workbench and retain original projects, workflow snapshots and the previous trusted installer before upgrading. For rollback, reopen the previous installer, confirm the switch, then verify the compute environment and ledger separately. Reopen the current installer for repair or removal. See [pending checks](docs/development-scope.md) for clean machines, new accounts, real restarts, power loss and a second device.

### Local interface and offline tests

Python 3.12 is recommended. The example fetches the public main branch. For a development build, use the matching candidate sources and documentation. Use an activated Python environment on Windows for the pip and Studio commands. Structure preparation alone requires no cluster installation.

~~~bash
git clone --branch main --single-branch https://github.com/Zoanthamine/Auto-ConfoNMR.git
cd Auto-ConfoNMR
python3.12 -m venv ../confonmr-env
source ../confonmr-env/bin/activate
python -m pip install -r requirements.txt
python -m pip install scipy
python web_studio.py
~~~

Alternatively run `python web_studio.py --no-browser --port 8765` and open `http://127.0.0.1:8765` locally. In another terminal with the same environment, run the following from the source folder. Choose a new directory for the demo.

~~~bash
python test_studio_v5.py
python test_gaussian_disabled.py
python test_ecd_v5.py
python test_gaussian_disabled.py --joint ../v5-demo-report
~~~

These tests use simulated quantum chemistry outputs and never submit to PBS. Verify software, MPI and actual calculations on your cluster separately.

The last command generates an A/B report with 45 distinct attachments. Each candidate's population table appears in both the overview and the details, so the [browser tests](tests/README.md#studio-browser-round-trips) click 47 links. Other reports vary with the data and enabled modules.

### Choosing a runtime

|Task|Entry point and limits|
|---|---|
|Check dependencies and settings|Run `python site_doctor.py` for [environment checks](docs/site-diagnostics.md), even if RDKit is missing. The default check leaves PBS unchanged and runs no calculations. The [read-only plan](docs/effective-plan.md) shows effective settings and per-candidate budgets.|
|Review and create a project|Studio starts in modeling and export mode. The practice ZIP option excludes sample peaks. Use [studio_setup.py](docs/studio-projects.md) to check a registered site, review the budget and freeze a project. No job is submitted.|
|Prepare a local project or configure PBS|Use the [local project commands](docs/local-project.md) to preview, freeze and verify a project without PBS. They launch no calculations. Cluster administrators can follow the [PBS site checks](docs/pbs-site-check.md).|
|Connect Windows to WSL2|A trusted Python client can [preview and freeze a project](docs/wsl-channel.md). With a private ledger it can also [register jobs, reconnect and resume report transfers](docs/wsl-jobs.md). Linux dispatch requires separate authorization.|
|Set up the desktop and local tools|Choose the [desktop package](docs/desktop-package.md) and [local compute setup](docs/local-setup.md) separately. Confirm system changes and choose when to restart Windows if required. Quick screening needs no ORCA. For [refinement](docs/local-refine.md), verify an existing licensed installation or supply an approved Linux ORCA 7.0.0 archive with matching Open MPI 4.1.8.|
|Review and manage local jobs|The trusted host checks the [private ledger](docs/local-ledger.md) and uses [Linux process supervision](docs/managed-linux.md). With manual [job control](docs/studio-runs.md), `studio_setup.py` requires `--run-policy` for queries and safe cancellation. Add `--allow-submit` for submissions and [retries](docs/candidate-recovery.md), or `--allow-publish` for publication and transfers. Closing or reloading the local wizard revokes window write access. Accepted jobs continue.|
|Use PBS or rehearse a remote workflow|At an authorized login node, create projects with `00_new_project.sh`, review them and submit separately. The [simulation](docs/pbs-wizard.md) checks host and account identity, reuses cluster tools first and rehearses adding missing components and transferring approved results. Installation, restricted package transfers and data export require site permission.|
|Access report files|Studio sandboxes report previews. A trusted Python host can start a separate [loopback service](docs/studio-control.md) to [register a published sample and download its verified public attachments](docs/studio-attachments.md).|

The WSL2 and Studio access guides are in Chinese.

### Linux cluster

Copy [the template](config/cluster.example.json) with `cp config/cluster.example.json config/cluster.json`. Replace all `/CHANGE_ME` paths.

|Setting|What to configure|
|---|---|
|`python`, `projects_root`, `scratch_root`|Environment interpreter, project storage and writable scratch accessible from compute nodes|
|`software.orca`, `software.openmpi`|Licensed ORCA 7.0.0 wrapper and matching OpenMPI installation|
|`software.crest`, `software.shermo`, `software.obabel`|CREST 3, Shermo and Open Babel executables. Check xTB on the compute-node PATH.|
|`resource_bundle`, `modules`, `path_prepend`, `ld_library_path_prepend`|Resource directory containing isostat, modules, executables and shared libraries|
|`scheduler`|Site queue, wall time and node resources. The example uses pub_cpu, 72 h, one node and eight cores with no PBS mem directive.|

Run `python cluster_config.py check`. If only batch execution fails, compare modules, paths, permissions and MPI on login and compute nodes. Keep credentials, site configuration and research files private.

## Creating a project

Prepare one stereochemically defined 3D SDF with explicit hydrogens per candidate. A PDB with correct elements and connectivity is also supported. Start file stems with a letter and use letters, digits, underscores or hyphens. All candidates share charge and multiplicity. Choose a new project directory outside the source tree.

|`--task-preset`|Calculation|
|---|---|
|`standard_nmr`|Fast and accurate shielding, simulated spectra and NOE|
|`economy_nmr`|Fast shielding, simulated spectra and NOE|
|`full_nmr`|Standard plus JHH|
|`full_evidence`|Full NMR plus ECD|
|`conformers_only`|Conformers with free energies or `--conformer-weight gfn2_energy` for screening. Use free energies for JHH or ECD.|

Choose **one** entry point. Keep all exported files together. The command-line example assumes neutral singlets, chloroform for NMR and methanol for ECD.

~~~bash
# Import an extracted Studio package
bash 00_new_project.sh /path/to/V5_demo --from-export /path/to/export/studio_export.json

# Or select structures, task and budget interactively
bash 00_new_project.sh

# Or prepare directly from SDF
bash 00_new_project.sh /path/to/V5_demo --inputs /path/A.sdf /path/B.sdf \
  --charge 0 --multiplicity 1 --solvent chloroform --budget-profile rigid \
  --task-preset full_evidence --ecd-solvent methanol --ecd-methods 01,02 --ecd-states 50
~~~

For a single NMR level, pass `--nmr-methods NMR_fast` or `--nmr-methods NMR_acc` when creating a project directly. Use `--no-openconf` for CREST alone. Only if a reserve calculation is needed, add `--nmr-methods NMR_fast,NMR_acc,NMR_ctrl`. Preparation freezes a workflow snapshot. Check `project.ini`, `计算方案.md` (plan), `参数预览/` (input previews) and the multi-candidate `input_hydrogen_alignment.json`. The PBS name uses up to 15 characters derived from the project name.

## Submission and recovery

Run inside the project. To run two candidates sequentially within one 12-core allocation, set `cores` to 12 in `project.ini` before submission. The default batch size is four. Larger sets split across jobs.

~~~bash
cd /path/to/V5_demo
python workflow/nmrflow.py check job.json
qstat -u "$USER"
bash 01_submit.sh --batch-size 2
bash 02_status.sh
~~~

Reports are generated after successful completion. Once atom maps exist and assignments are ready, check, compare and collect independently.

~~~bash
bash 03_compare.sh --check-only
bash 03_compare.sh
bash 04_collect.sh
~~~

- **Interrupted submission.** Check qstat, `提交记录.json` and `workflow/submissions.tsv` before retrying. Inspect `运行日志/run_*.log` and `过程文件/<candidate>/conformers/` for the last successful step.
- **Resume or extend.** Check the [submission records](docs/pbs-recovery.md) and confirm the final job state before correcting a failure. Previously accepted candidates remain excluded for the same calculation, even after the queue clears. Preserve the project and its receipts. Add accuracy after screening with `bash 01_submit.sh --append-methods NMR_acc`. Enable J or ECD in `project.ini` and resubmit if the underlying ensemble is unchanged.
- **Change experimental data.** Rerun comparison and collection only. Use a new project when changing structures, solvent, sampling, optimization or weighting. Preserve old job files and receipts.

## Experimental data

Place UTF-8 CSV files in the project root. For multiple samples use matching suffixes, such as `experiment_S1.csv`, `assignments_S1.csv`, `experiment_j_S1.csv` and `assignments_j_S1.csv`. Keep signal labels unique and match candidate IDs exactly.

**Shifts** in `experiment.csv` (ppm)

~~~csv
signal,nucleus,ppm
C1,C,21.4
C2,C,72.8
C3,C,174.2
H1,H,1.23
~~~

For experimental couplings, add an optional fourth column `j_hz` to `experiment.csv`. Enter space-separated magnitudes in Hz for ¹H rows only, for example `H1,H,1.23,9.5 6.6`. Leave unresolved values blank. Signal-level matching cannot identify a coupling partner. For assigned pairs, use `experiment_j.csv` and `assignments_j.csv` below.

**Assignments** in `assignments.csv`. The same experimental methyl signal can have different atom IDs across structures.

~~~csv
candidate,signal,atoms,hybridization,carbon_type,heavy_atom
A,C1,1,sp3,sp3-CH3,None
A,C2,2,sp3,sp3-CH2/CH/C,None
A,C3,3,sp2,X-C=O,None
A,H1,9;10;11,sp3,,None
B,C1,2,sp3,sp3-CH3,None
B,C2,1,sp3,sp3-CH2/CH/C,None
B,C3,3,sp2,X-C=O,None
B,H1,12;13;14,sp3,,None
~~~

- Use one-based calculation atom IDs from `过程文件/<candidate>/sampling/atom_map.json`. Separate equivalent atoms with semicolons. Cover each signal for every candidate. The ORCA adapter handles zero-based indexing.
- Specify `sp2` or `sp3` for DP4+. Leave the carbon class blank for protons. Use `None` when no heavy-atom correction is needed. Check skipped STS branches if corrections are unavailable. By default, exclude O–H, N–H and S–H signals across all candidates, including chelated phenolic OH. Contact occupancy is diagnostic only. On import, topology checks legacy X-C=O labels and missing C–Cl, C–Br and C–I flags. Changes appear in `sts_topology_audit.csv`. STS is skipped when the required heavy-atom correction is unavailable.
- **Unresolved CH₂.** Keep one experimental signal and map both protons in one row, for example `9;10`. Studio preserves the mapping for each candidate on export and reimport. A merged peak supplies no measured separation. Do not duplicate it as two identical shifts.
- **Resolved CH₂.** Give each proton its own row. Default `shift_rank` calls the higher shift Ha and the lower Hb within each method. These labels alone do not establish spatial orientation. Use `strict_assigned` or `locked_ch2_sites` when physical assignments are known. Review the J and NOE endpoints afterwards.
- For DP4+, each scored nucleus needs at least three valid signals. This example permits carbon scoring only. With insufficient carbon data, proton DP4+ can still run if enough proton signals are available. [StereoCheck](#stereocheck-v03) has separate minimum counts for both nuclei.

|File|Header|
|---|---|
|`experiment_j.csv`|`signal,j_hz,mode,bond_count,du4_class`|
|`assignments_j.csv`|`candidate,signal,atoms_a,atoms_b,du4_class`|
|`experiment_noe.csv`|`signal,intensity,is_reference,ref_distance_angstrom`|
|`assignments_noe.csv`|`candidate,signal,atoms_a,atoms_b`|
|`experiment_ecd.csv`|`wavelength_nm,delta_epsilon`|

Use `J1,-12.4,signed,2,` for a signed geminal coupling or `J2,7.2,magnitude,3,` for a vicinal magnitude. A corresponding assignment is `A,J1,7,8,`. Leave the legacy `du4_class` field blank. Take the magnitude only after averaging signed values.

For NOE, `A,N1,9;10;11,8` maps a methyl group to H8. Use positive intensities and at most one reference pair per sample, with distance in Å. For ECD, retain the sign of Δε in L mol⁻¹ cm⁻¹ and use wavelengths in nm.

## Diagnostic report

A project report requires successful verification of every candidate. Read `version` from `results/latest.json` and follow `samples[].report` in `results/<version>/manifest.json` to the sample’s `诊断报告.html`. If publication fails for any sample, the previous release stays available. Run `bash 03_compare.sh --prediction-only` to exclude all experimental inputs from this comparison. See the [publication and verification guide](docs/report-publication.md) (Chinese).

Keep the sample directory intact for relative download links. Selecting or dropping a single HTML file into Studio keeps embedded exports available, but cannot load companion files. Legacy directory previews retain their existing attachment allowlist.

The **fus_revised** input contains 13 carbon and seven proton signals before filtering. Only NMR shifts have matching experiments. JHH, NOE and ECD are predictions for this sample. The cluster acceptance run additionally checks the calibrated reserve method.

![Local diagnostic report showing DP4+ and STS for both candidates](docs/images/fus-report-en.png)

The 12-core run ranked **fus_01** first by both scores at all three levels. Its STS carbon MAE was 0.705 ppm with NMR_fast and 0.730 ppm with NMR_acc, compared with 4.743 and 4.665 ppm for fus_02. The report flags custom geometry and populations as exploratory. The selected conformers covered 96.32% of the population for fus_01, below the 99% target. A displayed 100.0000% is rounded within this candidate set. Expand each method to inspect individual signals.

|Question|Where to look|
|---|---|
|Which structures entered the average?|`sampling/sampling.json`, `conformers.json`, population tables and XYZ exports|
|Which nucleus drives the ranking?|`v5_candidates.csv` and Excel workbooks with carbon, proton and combined DP4+, STS Pmean, Prel, MAE and RMSD|
|Is the outlier an assignment issue?|2D residual maps, 3D structures, `v5_signals.csv`, `assignment_snapshot.csv` and `model_numbering.json`|
|Can I audit an individual prediction?|`per_conformer_shielding.csv`, `weighted_shielding.csv`, `weighted_JHH_fast.csv` and pairwise J/NOE tables. Simulated ¹H spectra can use first-order J splitting.|
|Does ECD agreement depend on shifting?|`ecd_methods.svg`, `ecd_metrics.csv`, `ecd_shift_scan.csv` and `ecd_cotton_effects.csv`|
|How do I preserve the analysis?|Archive `comparison_results.json`, `solvent_provenance.json`, `module_exports/`, experiments, snapshots and receipts. Within-sample regression residuals differ from external prediction errors.|

## StereoCheck v0.3

**Start with the row marked ★, then read the final conclusion and warnings.** StereoCheck reviews each candidate using existing shieldings and measured shifts. No additional quantum chemistry run is required. Lower scores indicate better overall agreement. Negative scores are normal and zero has no special meaning. The score cannot be converted into a probability that a structure is correct. It does not change DP4+ or STS rankings.

- **Eligibility.** Each participating method needs at least six independent ¹³C signals, five independent ¹H signals and at least one carbon stereocenter with three or more signals within three bonds. Check the reported reason if a candidate was skipped.
- **Model.** Use the row for the method you ran (`NMR_fast` or `NMR_acc`). When both are present, signal labels and experimental shifts must match. Read the joint result first and use the individual rows as cross-checks. `NMR_ctrl` does not enter the score. `full` denotes the model for a new scaffold. `Gxx` denotes a model trained with the corresponding scaffold group held out.
- **Cutoffs.** Use the lower and upper cutoffs on the same row. Classification uses unrounded values. Scores from different models are on different scales.

|Score|Initial assessment|What to check|
|---|---|---|
|Below the lower cutoff|Low residuals|Look for independent evidence. Other configurations may also fit.|
|Between the cutoffs, including both endpoints|Insufficient evidence|Check peak assignments and conformer populations, then review assigned JHH or NOE data.|
|Above the upper cutoff|Priority review|Start with the largest local outliers. Inspect nearby signed carbon and proton errors, ring CH₂ separations and gem-dimethyl shift differences.|

**Why the final assessment may differ.** A low-residual result changes to insufficient evidence if Fast and Acc disagree in classification, the Fast population sensitivity interval spans a cutoff, or an assigned ³JHH pair with explicit `bond_count=3` has an absolute error of at least 2.5 Hz. Missing experimental J values carry no penalty. For a largest ring above eight atoms or more than four rotatable bonds, the score is exploratory and receives no classification.

In the `fus_revised` replay, the joint `G02` model used cutoffs of −0.2229 and 0.2480. `fus_01` scored −1.0644 (low residuals) and `fus_02` scored 7.6390 (priority review). These cutoffs are specific to this model.

Under the sample’s `module_exports/stereocheck/`, see `stereocheck_summary.csv`, `stereocheck_results.json` and `report_<candidateID>.html` for each successfully scored candidate. Use local outliers to prioritize sites for review. The molecular cutoffs do not apply to individual sites. With Fast, check `module_exports/population/summary.json` for population sensitivity.

## Conformer search and populations

~~~mermaid
flowchart TD
  A["Numbered candidates"] --> B["CREST 3"]
  A --> C["Optional OpenConf"]
  B --> D["GFN2-xTB, geometry checks and clustering"]
  C --> D
  D --> E["Budget selection, B97-3c optimization and deduplication"]
  E --> F["Solution single points, frequencies and Shermo"]
  F --> G["Full populations for each candidate"]
  G --> H["Select conformers and renormalize"]
  G --> I["NOE distances"]
  H --> J["Shielding for DP4+ and STS"]
  H --> K["Optional JHH and ECD"]
  I --> L["Experimental comparison and report"]
  J --> L
  K --> L
~~~

CREST 3 explores conformations with iMTD-GC, GFN-FF and ALPB where available. Molecules with at most four rotatable bonds and 45 heavy atoms use a 6 kcal/mol search window. Others use 8. If sampling fails or fewer than 20% of frames qualify, the quick GFN2-xTB fallback uses 5 or 6 kcal/mol respectively. Above 200 frames isostat performs preliminary clustering. OpenConf adds up to 50 frames by default, processed separately with GFN2-xTB `-mdopt`. Check connectivity, stereochemistry and geometry before merging and deduplication.

|DFT budget|Window (kcal/mol)|Maximum per candidate|
|---|---:|---:|
|`ultra_rigid`|4|6|
|`rigid` (default)|5|10|
|`flexible`|5|15|
|`very_flexible`|6|25|

The DFT budget is independent of the search window. Override with `--cap 6`, for example.

1. Optimize in the gas phase at B97-3c, deduplicate and compute ωB97M-V/def2-TZVP single points with CPCM in the target solvent. Process B97-3c frequencies in single-point energy order. Reject imaginary modes. Skip further frequencies above 3.5 kcal/mol relative to the first accepted conformer.
2. Add the Shermo thermal correction at 298.15 K (`ilowfreq=2`, `intpvib=100`) to the electronic single point. Normalize `exp(−ΔG/RT)` within each candidate.
3. Keep the minimum and add conformers with ΔG ≤ 3 kcal/mol and populations ≥ 2%, stopping at 99% cumulative coverage if reached. Renormalize for NMR, JHH and ECD. NOE retains the full valid ensemble. `top_n` controls XYZ output only.
4. For populations of 80%, 19% and 1%, the first two accepted frames receive weights 80/99 and 19/99. A short distance in the last frame can still affect NOE.

For flexible polyols, `--hbond-profile polyol` samples distinct hydrogen-bond arrangements. Defaults are 15 frames within 5 kcal/mol and CPCM B97-3c optimization and frequencies. The single-point cutoff remains 3.5 kcal/mol. Compare against gas-phase geometries because this extends beyond the calibration protocol.

## Shielding benchmark

The project calls its chloroform dataset of **150 molecules** STX150. Tetramethylsilane (TMS) is calculated separately. The comparison uses common B97-3c geometries and 1,157 carbon and 911 proton shifts after filtering. Errors are in-sample mean absolute errors after linear scaling, in ppm. Times cover shielding alone.

|Engine and method|Cores|¹³C MAE|¹H MAE|Wall min|Core-hours|
|---|---:|---:|---:|---:|---:|
|Gaussian 16 m01 · B3LYP/6-31G(d) PCM|16|1.692|0.120|90.4|24.10|
|Gaussian 16 m02 · mPW1PW91/6-311+G(d,p) PCM|16|1.459|0.100|180.0|47.99|
|ORCA 7 NMR_fast · PBE0/pcSseg-1 CPCM|8|1.480|0.112|110.5|14.73|
|ORCA 7 NMR_acc · PBE0/pcSseg-2 CPCM|8|1.459|0.095|215.1|28.69|
|ORCA 7 NMR_ctrl · revTPSS/pcSseg-1 CPCM|8|1.899|0.107|100.2|13.36|
The fast method saved 38.9% of core-hours versus Gaussian m01 while reducing MAE by 0.212 ppm for carbon and 0.008 ppm for protons. Against m02 it saved 69.3% with errors higher by 0.021 and 0.012 ppm respectively. The accurate method took 35.1 extra wall minutes versus m02 using eight instead of 16 cores. These data cannot establish end-to-end speed, identification success or cross-engine leave-one-out superiority.

## Calibration and scoring

### DP4+ and chemical shifts

Subtract the weighted shielding from the same-method TMS reference to obtain δᵤ. Fit `δᵤ = m × δexp + b` separately for each nucleus. The global prediction `(δᵤ − b) / m` needs no new experimental data. Leave-one-out validation excludes all signals of one molecule before each refit.

|Method|Carbon m / b|Proton m / b|Leave-one-molecule-out MAE, C / H (ppm)|
|---|---|---|---|
|NMR_fast|1.052976 / 1.400652|1.087904 / −0.187794|1.484 / 0.113|
|NMR_acc|1.087097 / 1.700719|1.098842 / −0.144017|1.463 / 0.095|
|NMR_ctrl|0.989578 / 3.379153|1.037958 / −0.069915|1.906 / 0.107|
For experimental comparison, DP4+ also fits each candidate by nucleus. Each method has six Student-t distributions covering unscaled sp², unscaled sp³ and scaled errors for each nucleus. The scaled location is fixed at zero. The report separates global predictions and candidate-specific fits. Relative scores depend on the candidate pool and common eligible nuclei.

### STS scheme C

The cleaned STS 2020 set contains 949 assigned carbon shifts from 98 compounds. Predict `δ = a × σ + b` directly using one of ten environments without fitting the unknown molecule.

|Environment|`carbon_type`|
|---|---|
|Saturated methyl and other saturated carbon|`sp3-CH3`, `sp3-CH2/CH/C`|
|Alkenes and aromatics with two, one or zero H|`sp2-CH2`, `sp2-CH`, `sp2-C`|
|Aldehydes/ketones, esters/amides, carboxylic acids|`C=O`, `X-C=O`, `COOH`|
|Protonated and unprotonated sp carbon|`sp-CH`, `sp-C`|

Fit a class independently within a solvent when it has at least 15 observations from six molecules and a shielding standard deviation ≥ 4 ppm. Otherwise center within each solvent, estimate a shared slope for the class and restore separate intercepts. The two routine methods and the reserve method have 90 parameter sets across three solvents.

|Method|Leave-one-molecule-out MAE / RMSD (ppm)|MAE reduction vs scheme A (ppm)|
|---|---|---|
|NMR_fast|1.167 / 1.610|0.149，95% CI 0.075–0.237|
|NMR_acc|1.116 / 1.532|0.132，95% CI 0.074–0.201|
|NMR_ctrl|1.414 / 2.027|Not reported|
The intervals use 5,000 paired molecular bootstrap samples against the earlier ORCA fitting strategy. Accurate-method MAEs are 1.073, 1.213 and 1.103 ppm in CDCl₃, DMSO and CD₃OD. Validation used fixed assignments and B97-3c electronic Boltzmann populations at 298.15 K. Production uses Shermo free energies.

Each class stores normal and Student-t fits to held-out predicted-minus-experimental errors. Pmean is the geometric mean of two-sided Student-t probabilities. Prel normalizes their product across candidates within a method. **Never multiply DP4+ by STS. They share the same shieldings.**

Use the [registry](profiles/v5_orca7/v5_registry.json) and [scheme C parameters](profiles/v5_orca7/sts2020_schemeC_profiles.json) directly. [Scheme A](profiles/v5_orca7/sts2020_v2_profiles.json) is archived. Only [re-exporting](profiles/v5_orca7/export_sts_schemeC_profile.py) requires S4/S5 tables under `AUTOCONFONMR_SI_TABLES`.

### Solvent transfer

Use target-solvent CPCM for solution single points and shielding. All DP4+ error models come from chloroform. The following choices affect postprocessing.

|Target|STS source|Fast and accurate TMS|
|---|---|---|
|Chloroform, DMSO, methanol|Matched|Matched|
|Dichloromethane, benzene|Chloroform|Matched|
|Acetone, pyridine|DMSO|Matched|
|THF|Chloroform|Chloroform proxy|
|Acetonitrile, DMF|DMSO|DMSO proxy|
|Water|Methanol|Methanol proxy|

The reserve method has only chloroform TMS. Transfer to the other eight solvents has no independent validation. Review exchange, ionization and specific interactions. CREST samples pyridine systems in the gas phase. Check `solvent_provenance.json`.

### JHH, NOE and ECD

**JHH_fast** uses gas-phase ORCA 7 B3LYP/G with pcJ-1, TightSCF, DEFGRID3, RIJCOSX and AutoAux. Only the Fermi contact term (`ssfc`) is computed. For 165 experimental couplings across 66 Bally–Rablen molecules, the zero-intercept slope `Σxy / Σx²` maps computed FC to experimental J. Apply `J = 0.91559 × ⟨FC⟩` once after signed population averaging. Leave-one-out MAE was 0.4157 Hz and RMSD 0.5984 Hz. The published Gaussian reference had a lower MAE of 0.3673 Hz.

In a separate comparison of 8,157 proton pairs in 31 DU4 natural-product configurations, pcJ-1 took 3.374 h versus 15.243 h for pcJ-2 on eight cores. The 0.0570 Hz RMS difference measures agreement between predictions only. No additional DU4 scaling is applied.

**NOE** averages r⁻⁶ over all mapped endpoint combinations within each conformer, then over full populations, and raises the result to −1/6. Include the three methyl hydrogens together and distinguish nonequivalent methylene protons. This static model omits detailed relaxation dynamics.

**ECD** uses closed-shell singlets, CAM-B3LYP and PBE0 with ma-def2-TZVP, def2/J, RIJCOSX, SmartSCF and independent SMD solvent selection (default methanol). Full TDDFT uses 50 states, velocity gauge, 0.35 eV FWHM and a 190–400 nm grid at 1 nm spacing. Compare raw, user-shifted and exploratory spectra separately. The ±20 nm scan uses fixed experimental points and does not update settings. Review opposite Cotton-effect signs and short-wavelength coverage. Avoid sign inversion or selecting a functional solely by maximum correlation.

### Optional STS scaling sensitivity analysis

The primary report retains scheme C. To examine the effect of within-candidate linear adjustment, supply a single sample directory containing `v5_signals.csv` and `structure_ensembles.json`, followed by a new output directory.

```bash
python -B sts_sensitivity.py results/comparison_RUN/SAMPLE sts_review_SAMPLE
```

For candidates containing carbons directly bonded to `Cl`, `Br`, `S`, or `sp3-C-OSO2R`, explicitly pass the standalone exploratory ORCA heavy-atom profile:

```bash
python -B sts_sensitivity.py results/comparison_RUN/SAMPLE sts_review_SAMPLE --heavy profiles/v5_orca7/sts_heavy_exploratory.json
```

See `candidates.csv` for Pmean, Prel and regression coefficients, `signals.csv` for site-level errors and log contributions, and `sources.json` for input hashes. The `native` branch reproduces scheme C. Three matched models use separate error distributions fitted on the same 761 calibration signals. They predict directly (`direct`), adjust the intercept (`offset`), or fit both slope and intercept (`SC`). Three carbon signals trigger a fallback to native scoring. Fewer than three prevent comparison.

`sts_heavy_exploratory.json` covers three ORCA protocols (`NMR_fast`, `NMR_acc`, `NMR_ctrl`) across seven uniquely assigned classes (`Br_sp3`: 14, `Br_sp2`: 8, `S_sp2`: 9, `S_sp3`: 11, `Cl_sp2`: 17, `Cl_sp3`: 13, `sp3-C-OSO2R_sp3`: 10 compounds; `Cl_sp2` spans CD₃OD/CDCl₃/DMSO, `Cl_sp3` spans CD₃OD/CDCl₃, `Br_sp2` spans CDCl₃/DMSO, and the other four cover CDCl₃ only). Out-of-range shielding or unseen solvents emit `extrapolation` / `new_solvent` flags. All branches are for sensitivity analysis only; do not select a branch by its score on a given sample or substitute Gaussian parameters.

RC2 automatically applies exploratory shielding corrections at supported sites before direct Scheme C prediction. The standalone review script requires explicit `--heavy`. The main report never selects offset or SC automatically. Signal exports retain raw shieldings and `STS_HX_sigma_ppm`. Candidate exports include extrapolation or skip notes in `STS_review`. Multiple substitutions, conflicting assignments and unsupported classes block the affected STS comparison. DP4+ is evaluated separately.

## References and licenses

[DP4+](https://doi.org/10.1021/acs.joc.5b02396) · [STS](https://doi.org/10.1021/acs.joc.0c01451) · [Bally–Rablen](https://doi.org/10.1021/jo200513q) · [DU4](https://doi.org/10.1021/jo501781b) · [ECD broadening](https://doi.org/10.1007/s11418-013-0768-x) · [Historical sources](docs/REFERENCES.md)

Original code, documentation and templates use the [MIT License](LICENSE). See [third-party notices](LICENSE_NOTICE.md) and the [resource inventory](confonmr-resources/README.md) for separate terms.
