#!/usr/bin/env bash
# Entrypoint for the Linux local scheduler; frozen by project_console.prepare.
set -Eeuo pipefail
IFS=$'\n\t'
readonly WORKFLOW_HOME='__PROJECT_WORKFLOW__'

usage() {
  printf 'Usage: %s [--foreground]\n' "${0##*/}"
}

case "${1:-}" in
  -h|--help) usage; exit 0 ;;
esac
if (( $# > 1 )) || [[ $# == 1 && "$1" != --foreground ]]; then
  usage >&2
  exit 2
fi
: "${JOB_CONFIG:?Submit with an absolute JOB_CONFIG}"
python_exec="${CONFONMR_PYTHON:-}"
if [[ -z "$python_exec" ]]; then
  python_exec="$(command -v python3 || command -v python)" || {
    printf 'A Python 3 executable is required for the Linux local scheduler.\n' >&2
    exit 2
  }
fi
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
exec "$python_exec" "$WORKFLOW_HOME/local_runner.py" "$WORKFLOW_HOME" "$@"
