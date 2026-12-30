#!/bin/sh
set -eu
umask 077
unset LD_PRELOAD LD_LIBRARY_PATH CDPATH
export PATH=/usr/bin:/bin
cd -P -- "$(/usr/bin/dirname -- "$0")"
image="$PWD/image"
python="$image/runtime/bin/python3.12"
maintain="$PWD/support/maintain.py"

repair() {
    message="Auto-ConfoNMR: $1
Open the Ubuntu software installer. Repair the dependencies of confonmr-internal,
then reopen the verified Ubuntu 22.04 package. Existing projects can stay in place."
    printf '%s\n' "$message" >&2
    /usr/bin/xmessage -center -title 'Auto-ConfoNMR | Dependencies' "$message" || :
    exit 1
}

for binary in "$python" "$image/packages/playwright/driver/node" "$image"/browsers/*/chrome-linux64/chrome; do
    [ -x "$binary" ] || repair "Missing desktop executable."
    libraries=$(LC_ALL=C /usr/bin/ldd "$binary") || repair "Cannot load desktop libraries."
    case "$libraries" in
        *"not found"*)
            missing=$(printf '%s\n' "$libraries" | /usr/bin/awk '/=> not found/ { print $1 }')
            repair "Missing shared library: $missing" ;;
    esac
done
# Jammy fontconfig resolves the bundled relative fonts directory from cwd.
# Keep GTK's setup prompts legible even without system CJK fonts.
cd -P -- "$image/graphics" || repair "Missing private graphics directory."
"$python" -ISB -X utf8 "$maintain" "$image" || repair "Setup did not complete."
