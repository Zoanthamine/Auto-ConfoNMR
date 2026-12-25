#!/usr/bin/env bash
# Slurm executes a spool copy. Resource requests are passed by the submitter.
set -Eeuo pipefail
readonly WORKFLOW_HOME='__PROJECT_WORKFLOW__'

if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
  printf 'Usage: submit via 01_submit.sh with a Slurm site configuration.\n'
  exit 0
fi
if (( $# != 0 )); then
  printf 'Unexpected Slurm wrapper arguments. Use --help for usage.\n' >&2
  exit 2
fi
: "${JOB_CONFIG:?Submit with an absolute JOB_CONFIG}"
: "${SLURM_JOB_ID:?A Slurm allocation is required}"
if [[ ! "$SLURM_JOB_ID" =~ ^[0-9]*[1-9][0-9]*$ ]]; then
  printf 'Invalid Slurm job ID.\n' >&2
  exit 2
fi
export CONFONMR_SCHEDULER=slurm
export CONFONMR_JOB_ID="$SLURM_JOB_ID"
if [[ "${CONFONMR_SLURM_KEEP_CLUSTER:-0}" == 1 ]]; then
  cluster="${SLURM_CLUSTER_NAME:-}"
  if [[ ! "$cluster" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ || "${cluster,,}" == all ]]; then
    printf 'Invalid or missing Slurm cluster name for a routed job.\n' >&2
    exit 2
  fi
  export CONFONMR_JOB_ID="$SLURM_JOB_ID;$cluster"
fi
workdir="${SLURM_SUBMIT_DIR:-${JOB_CONFIG%/*}}"
export CONFONMR_WORKDIR="${workdir:-/}"

# Do not inherit an old project's scratch override via --export=ALL.
unset CONFONMR_SCRATCH_DIR
if [[ "${CONFONMR_SLURM_USE_TMPDIR:-0}" == 1 && -n "${SLURM_TMPDIR:-}" && -d "$SLURM_TMPDIR" ]]; then
  export CONFONMR_SCRATCH_DIR="$SLURM_TMPDIR"
fi
exec "$BASH" "$WORKFLOW_HOME/run_nmr_core.sh"
