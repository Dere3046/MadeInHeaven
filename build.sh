#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
for python in "${PYTHON:-}" python3 python3.14 python3.13 python3.12 python; do
    [ -n "$python" ] || continue
    if command -v "$python" >/dev/null 2>&1 &&
       "$python" -c 'import sys; sys.exit(sys.version_info < (3,12))' 2>/dev/null; then
        exec "$python" -B "$root/tools/build_builder.py" "$@"
    fi
done
echo 'Python 3.12 or newer required' >&2
exit 2
