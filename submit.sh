#!/usr/bin/env bash
# Internal helper; users normally call the project's 01_submit.sh.
set -Eeuo pipefail
IFS=$'\n\t'
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR
if [[ $# -lt 1 || $# -gt 2 ]]; then
  printf 'Usage: %s /absolute/path/job.json [candidate_subset]\n' "$0" >&2
  exit 2
fi
config="$(readlink -f -- "$1")"
if [[ "$config" == *','* || "$config" == *' '* || "$config" == *$'\n'* ]]; then
  printf 'PBS configuration path must not contain spaces, commas or newlines.\n' >&2
  exit 2
fi
if [[ ! -f "$SCRIPT_DIR/cluster_runtime.sh" ]]; then
  printf 'Use 00_new_project.sh to create a fixed project first.\n' >&2
  exit 2
fi
project="$(dirname -- "$config")"
if [[ "$project/workflow" != "$SCRIPT_DIR" || -e "$project/local-freeze.json" ]]; then
  printf 'This helper only accepts its own PBS project.\n' >&2
  exit 2
fi
# shellcheck disable=SC1091
source "$SCRIPT_DIR/cluster_runtime.sh"
readonly PYTHON="${CONFONMR_PYTHON:?Missing Python in project environment}"
"$PYTHON" "$SCRIPT_DIR/nmrflow.py" check "$config"
args_text="$("$PYTHON" "$SCRIPT_DIR/cluster_config.py" scheduler-args "$config")"
mapfile -t scheduler_args <<< "$args_text"
subset=""
variable_string="JOB_CONFIG=$config"
if [[ $# -eq 2 ]]; then
  subset="${2//,/:}"
  if [[ ! "$subset" =~ ^[A-Za-z0-9_-]+(:[A-Za-z0-9_-]+)*$ ]]; then
    printf 'Candidate subset must contain comma- or colon-separated IDs (letters, digits, _ or -).\n' >&2
    exit 2
  fi
  tag="b_$(printf '%s' "$subset" | sha256sum | cut -c1-8)"
  variable_string="$variable_string,CANDIDATE_SUBSET=$subset,BATCH_TAG=$tag"
fi
job_id="$(qsub "${scheduler_args[@]}" -v "$variable_string" "$SCRIPT_DIR/run_nmr.pbs")"
printf '%s\t%s\t%s\n' "$(date -Is)" "$job_id" "$config" >> "$SCRIPT_DIR/submissions.tsv"
printf 'Submitted %s. Monitor with qstat -f %s\n' "$job_id" "$job_id"
