#!/usr/bin/env bash
# V6.2 setup and project creation. No queue submission.
set -euo pipefail
umask 077
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "$root/code.sha256" ]]; then
    (cd -- "$root" && sha256sum -c code.sha256 --quiet) || {
        echo '安装文件缺失或与校验清单不一致，请核对压缩包后重新解压。' >&2
        exit 2
    }
fi
py="${CONFONMR_PYTHON:-python3}"
if [[ -z "${CONFONMR_PYTHON:-}" ]]; then
    for profile in "$root/config/cluster.v62.json" "$root/config/cluster.json"; do
        if [[ -f "$profile" ]]; then
            py="$(python3 -I -B -c 'import json,sys;print(json.load(open(sys.argv[1],encoding="utf-8-sig"))["python"])' "$profile")"
            break
        fi
    done
fi
if ! "$py" -B -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    printf '请选择可信的 Python 3.10+，推荐 3.12。请输入可执行文件的绝对路径 > '
    read -r py || { echo '请先设置 CONFONMR_PYTHON。' >&2; exit 2; }
    [[ "$py" == /* && -x "$py" ]] || { echo '无法启动 Python'; exit 2; }
    if ! "$py" -B -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
        echo 'V6.2 向导需 Python 3.10+' >&2
        exit 2
    fi
fi
exec "$py" -B -X utf8 "$root/v62_setup.py" "$@"
