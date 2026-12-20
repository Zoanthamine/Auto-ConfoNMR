#!/usr/bin/env bash
# Internal runner; scheduler wrappers normalize the allocation environment.
set -Eeuo pipefail
IFS=$'\n\t'
trap 'printf "Workflow stopped at line %s; retain logs.\n" "$LINENO" >&2' ERR

: "${JOB_CONFIG:?Submit with an absolute JOB_CONFIG}"
scheduler="${CONFONMR_SCHEDULER:-}"
if [[ -z "$scheduler" && -n "${PBS_JOBID:-}" ]]; then
  scheduler=pbs
fi
job_id="${CONFONMR_JOB_ID:-}"
if [[ "$scheduler" == pbs ]]; then
  job_id="${job_id:-${PBS_JOBID:-}}"
fi

# submit.sh passes a canonical path. Retain the old target-project behavior
# on direct invocations with a symbolic link to a job configuration.
project_config="$JOB_CONFIG"
if [[ -L "$project_config" ]]; then
  project_config="$(readlink -f -- "$project_config")"
fi
PROJECT_DIR="$(cd -- "$(dirname -- "$project_config")" && pwd -P)"
readonly PROJECT_DIR
workdir="${CONFONMR_WORKDIR:-}"
runtime_loaded=0
case "$scheduler" in
  lsf|sge|custom)
    # Some schedulers spool the executable into a different directory. Use
    # only the frozen workflow that belongs to the submitted job configuration.
    : "${CONFONMR_WORKFLOW_HOME:?Missing frozen workflow path}"
    WORKFLOW_HOME="$(cd -- "$CONFONMR_WORKFLOW_HOME" && pwd -P)"
    if [[ "$WORKFLOW_HOME" != "$(cd -- "$PROJECT_DIR/workflow" && pwd -P)" ]]; then
      printf 'Frozen workflow does not match JOB_CONFIG.\n' >&2
      exit 2
    fi
    source "$WORKFLOW_HOME/cluster_runtime.sh"
    runtime_loaded=1
    context="$("${CONFONMR_PYTHON:?Missing Python}" "$WORKFLOW_HOME/cluster_config.py" runtime-context)"
    context="${context//$'\r'/}"  # runtime-context forbids embedded carriage returns.
    mapfile -t context_fields <<< "$context"
    if [[ "${context_fields[0]:-}" != "$scheduler" || -z "${context_fields[1]:-}" ]]; then
      printf 'Missing or mismatched scheduler allocation.\n' >&2
      exit 2
    fi
    job_id="${context_fields[1]}"
    workdir="${context_fields[2]:-}"
    ;;
  pbs|slurm|local)
    WORKFLOW_HOME="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
    if [[ "$scheduler" == pbs ]]; then
      workdir="${workdir:-${PBS_O_WORKDIR:-}}"
    fi
    ;;
  *) printf 'Unsupported or missing scheduler context.\n' >&2; exit 2 ;;
esac
readonly WORKFLOW_HOME
if [[ -z "$job_id" || "$job_id" == */* || "$job_id" == *\\* || "$job_id" =~ [[:space:][:cntrl:]] ]]; then
  printf 'Missing or unsafe scheduler job ID.\n' >&2
  exit 2
fi
workdir="${workdir:-$PROJECT_DIR}"
export CONFONMR_SCHEDULER="$scheduler" CONFONMR_JOB_ID="$job_id" CONFONMR_WORKDIR="$workdir"

mkdir -p "$PROJECT_DIR/运行日志"
printf -v timestamp '%(%Y%m%d_%H%M%S)T' -1
readonly RUN_LOG="$PROJECT_DIR/运行日志/run_${timestamp}_${job_id}.log"
exec > >(tee -a "$RUN_LOG") 2>&1
export PYTHONUNBUFFERED=1 NMR_STREAM_LOG=1 NMR_PROJECT_DIR="$PROJECT_DIR"
printf 'ConfoNMR项目：%s\n作业：%s\n节点：%s\n完整输出：%s\n' "$PROJECT_DIR" "$job_id" "$(hostname)" "$RUN_LOG"

# Generated inside this project from the explicitly configured site settings.
if (( ! runtime_loaded )); then
  # shellcheck disable=SC1091
  source "$WORKFLOW_HOME/cluster_runtime.sh"
fi
readonly PYTHON="${CONFONMR_PYTHON:?Project runtime environment is missing}"
finish() {
  local result=$?
  trap - EXIT
  set +e
  "$PYTHON" "$WORKFLOW_HOME/project_views.py" "$PROJECT_DIR" --copy
  printf '%s运行结束，返回值：%s；过程文件已整理。\n' "${scheduler^^}" "$result"
  exit "$result"
}
trap finish EXIT

BATCH_TAG="${BATCH_TAG:-}"
CANDIDATE_SUBSET="${CANDIDATE_SUBSET:-}"
# The shell guard catches repeated jobs for the same batch. Python also locks each candidate.
if [[ -n "$BATCH_TAG" ]]; then
  readonly LOCK_FILE="${JOB_CONFIG}.${BATCH_TAG}.run.lock"
else
  readonly LOCK_FILE="${JOB_CONFIG}.run.lock"
fi
exec 9>"$LOCK_FILE"
flock -n 9 || { printf 'This configuration already has an active calculation.\n' >&2; exit 1; }
OMP_NUM_THREADS="$("$PYTHON" -c 'import json,sys;print(json.load(open(sys.argv[1], encoding="utf-8-sig"))["cores"])' "$JOB_CONFIG")"
export OMP_NUM_THREADS
ulimit -s unlimited 2>/dev/null || ulimit -s 2097152 2>/dev/null || true
export OMP_STACKSIZE="${OMP_STACKSIZE:-4G}"
printf '\nLoaded modules:\n'
if type module >/dev/null 2>&1; then
  ( set +u; module list ) 2>&1 || true
fi

cd -- "$workdir"
"$PYTHON" "$WORKFLOW_HOME/nmrflow.py" check "$JOB_CONFIG"
if [[ -n "$CANDIDATE_SUBSET" ]]; then
  printf 'Candidate subset: %s (batch tag: %s)\n' "$CANDIDATE_SUBSET" "${BATCH_TAG:-none}"
  "$PYTHON" "$WORKFLOW_HOME/nmrflow.py" run "$JOB_CONFIG" --candidates "$CANDIDATE_SUBSET"
else
  "$PYTHON" "$WORKFLOW_HOME/nmrflow.py" run "$JOB_CONFIG"
fi
