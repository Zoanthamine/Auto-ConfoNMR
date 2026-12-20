#!/usr/bin/env bash
# Create a fixed project snapshot; no calculation is submitted.
set -Eeuo pipefail
IFS=$'\n\t'
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR
if [[ -n "${CONFONMR_PYTHON:-}" ]]; then
  PYTHON="$CONFONMR_PYTHON"
elif [[ -f "$SCRIPT_DIR/config/cluster.json" ]]; then
  # System Python only reads JSON; the configured environment runs the workflow.
  if python3 -c 'import sys; sys.exit(sys.version_info.major != 3)' >/dev/null 2>&1; then
    bootstrap=python3
  elif python -c 'import sys; sys.exit(sys.version_info.major != 3)' >/dev/null 2>&1; then
    bootstrap=python
  else
    printf '请将 Python 3 加入 PATH，或设置 CONFONMR_PYTHON。\n' >&2
    exit 2
  fi
  PYTHON="$(PYTHONUTF8=1 "$bootstrap" -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8-sig"))["python"])' "$SCRIPT_DIR/config/cluster.json")"
else
  printf '请先按 docs/MIGRATION.md 配置 config/cluster.json。\n' >&2
  exit 2
fi
readonly PYTHON
exec "$PYTHON" "$SCRIPT_DIR/project_console.py" prepare "$@"
