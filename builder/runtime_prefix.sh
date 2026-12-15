set -eu
umask 077
[ -x /system/bin/toybox ] || { echo 'Android system shell required' >&2; exit 2; }
tb=/system/bin/toybox
d=$("$tb" mktemp -d /data/local/tmp/mih-run.XXXXXXXX)
trap '"$tb" rm -rf "$d"' EXIT
"$tb" tail -c +@OFFSET@ -- "$0" > "$d/run.tar.gz"
got=$("$tb" sha256sum "$d/run.tar.gz")
[ "${got%% *}" = "@SHA256@" ] || { echo 'Runtime archive is corrupt' >&2; exit 3; }
"$tb" tar -xzf "$d/run.tar.gz" -C "$d"
set -o pipefail
"$d/loader" "$@" 2>&1 |
while IFS= read -r line || [ -n "$line" ]; do
    printf '%s\n' "$line"
    /system/bin/log -t MadeInHeavenLoader -- "$line" || :
done
exit $?
