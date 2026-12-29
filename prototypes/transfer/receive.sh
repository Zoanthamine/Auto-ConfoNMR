#!/bin/bash
# B02 disposable receiver. Input is data only. No decompression, installation or execution.
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin LC_ALL=C
[[ $# == 3 && $1 =~ ^[1-9][0-9]{0,10}$ && $2 =~ ^[0-9a-f]{64}$ && $3 =~ ^[1-9][0-9]{0,10}$ ]] || exit 64
size=$1 digest=$2 budget=$3
(( size <= 8*1024*1024*1024 )) || exit 64
root=$(mktemp -d /tmp/confonmr-b02.XXXXXXXXXX)
part=$root/archive.partial
ready=$root/archive.ready
cleanup() {
    # Only these two files inside the directory created above belong to this probe.
    [[ $root =~ ^/tmp/confonmr-b02\.[[:alnum:]]{10}$ ]] || return
    unlink "$part" 2>/dev/null || true
    unlink "$ready" 2>/dev/null || true
    rmdir "$root"
}
trap cleanup EXIT
available=$(df -B1 --output=avail "$root" | tail -n1 | tr -d ' ')
[[ $available =~ ^[0-9]+$ ]] || exit 65
if (( available < size + 16777216 || budget < size )); then
    echo "space $available 0 0 -"
    exit 20
fi
# The small preflight response prevents the client filling a closed pipe.
echo "ready $available"
head -c "$((size + 1))" > "$part"
received=$(stat -c %s "$part")
hash=$(sha256sum "$part" | cut -d' ' -f1)
if (( received != size )) || [[ "$hash" != "$digest" ]]; then
    [[ ! -e "$ready" ]]
    echo "rejected $available $received 0 $hash"
    exit 21
fi
# A hard link creates the visible name atomically, without replacing any file.
ln "$part" "$ready"
unlink "$part"
[[ -f "$ready" && $(stat -c %s "$ready") == "$size" ]]
echo "verified $available $received 1 $hash"
