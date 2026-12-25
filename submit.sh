#!/usr/bin/env bash
# Internal helper; users normally call the project's 01_submit.sh.
set -Eeuo pipefail
IFS=$'\n\t'
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR
if [[ $# -lt 1 || $# -gt 3 ]]; then
  printf 'Usage: %s /absolute/path/job.json [candidate_subset] [--foreground]\n' "$0" >&2
  exit 2
fi
if [[ ! -f "$SCRIPT_DIR/cluster_runtime.sh" ]]; then
  printf 'Use 00_new_project.sh to create a fixed project first.\n' >&2
  exit 2
fi
# shellcheck disable=SC1091
source "$SCRIPT_DIR/cluster_runtime.sh"
readonly PYTHON="${CONFONMR_PYTHON:?Missing Python in project environment}"
if [[ -f "$SCRIPT_DIR/submission.py" ]]; then
  exec "$PYTHON" "$SCRIPT_DIR/submission.py" "$@"
fi
if [[ $# -gt 2 ]]; then
  printf 'This frozen workflow only supports the legacy PBS entry.\n' >&2
  exit 2
fi

# Old frozen/test runtimes may provide a shell function that only handles the
# workflow CLI. Use a real Python for path and submission metadata in that case.
utility_python="$PYTHON"
if [[ "$(type -t "$PYTHON")" == function ]]; then
  if command python3 -c 'import sys; sys.exit(sys.version_info.major != 3)' >/dev/null 2>&1; then
    utility_python=python3
  elif command python -c 'import sys; sys.exit(sys.version_info.major != 3)' >/dev/null 2>&1; then
    utility_python=python
  else
    printf 'A Python 3 executable is required for submission metadata.\n' >&2
    exit 2
  fi
fi

# Only a legacy unsupported action (or the old qsub-argument stub response)
# falls back to PBS. A recognized non-PBS backend must never invoke qsub.
if scheduler="$("$PYTHON" "$SCRIPT_DIR/cluster_config.py" scheduler-type 2>&1)"; then
  case "$scheduler" in
    ''|-q$'\n'*) scheduler=pbs ;;
  esac
else
  status=$?
  if [[ "$scheduler" == *"invalid choice: 'scheduler-type'"* ]]; then
    scheduler=pbs
  else
    printf '%s\n' "$scheduler" >&2
    exit "$status"
  fi
fi
if [[ "$scheduler" != pbs ]]; then
  printf 'Scheduler %s is not supported by this submit.sh; no job was submitted.\n' "$scheduler" >&2
  exit 2
fi

config="$(PYTHONUTF8=1 command "$utility_python" -c '
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve().as_posix()
if any(char in path for char in ", \n\r\t"):
    sys.stderr.write("PBS configuration path must not contain spaces, commas or newlines.\n")
    sys.exit(2)
print(path)
' "$1")"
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
  tag="$(command "$utility_python" -c 'import hashlib, sys; print("b_"+hashlib.sha256(sys.argv[1].encode("ascii")).hexdigest()[:8])' "$subset")"
  variable_string="$variable_string,CANDIDATE_SUBSET=$subset,BATCH_TAG=$tag"
fi
# Prepare metadata before qsub; an accepted job should not depend on starting
# another interpreter before its submission record can be written.
timestamp="$(command "$utility_python" -c 'from datetime import datetime; print(datetime.now().astimezone().isoformat(timespec="seconds"))')"
submit_output="$(qsub "${scheduler_args[@]}" -v "$variable_string" "$SCRIPT_DIR/run_nmr.pbs")"
job_id=
while IFS= read -r line; do
  line="${line#"${line%%[![:space:]]*}"}"
  line="${line%"${line##*[![:space:]]}"}"
  if [[ -n "$line" ]]; then
    job_id="$line"
    break
  fi
done <<< "$submit_output"
# Match the PBS scalar/array ID forms without depending on the new Python CLI.
pbs_job_id='^[0-9]+(\[[0-9]*\])?(\.[A-Za-z0-9][A-Za-z0-9_.-]*)?(@[A-Za-z0-9][A-Za-z0-9_.-]*)?$'
if [[ ! "$job_id" =~ $pbs_job_id ]]; then
  printf 'qsub returned success without a recognizable PBS job ID; check the queue before retrying.\n' >&2
  exit 1
fi
printf '%s\t%s\t%s\n' "$timestamp" "$job_id" "$config" >> "$SCRIPT_DIR/submissions.tsv"
printf 'Submitted %s. Monitor with qstat -f %s\n' "$job_id" "$job_id"
