#!/usr/bin/env bash
# Bake a Go2 app-pairing AES key into a rootfs image, on your PC (Linux), before flashing.
#
#   tools/bake_aes_key.sh <rootfs .img or .img.gz> <32-hex key> [-o <out dir>] [--keep-img]
#
# The robot keeps its pairing key as 16 raw bytes in /unitree/etc/key/aes_key.bin. A freshly
# flashed rootfs has none, so the robot generates a new random one at first boot. If the robot
# ever ran firmware 1.1.15, Unitree's cloud already holds its original key and the app can no
# longer connect with a new one. Fetch that key from the cloud (unitree-fetch-aes-key from
# unitree_webrtc_connect, or unitree_ui) and bake it into the image with this script.
#
# Output: a NEW image next to the input (or in -o), with the key in its name:
#   go2_1.1.15_vanilla_pro_no_aes_key_v1_84f9ead6.img.gz
#   -> go2_1.1.15_vanilla_pro_aes_<key>_v1_<md5>.img.gz  (+ .md5)
# (_vN = image revision, the last 8 hex = the first 8 of that archive's own md5)
# The input is never modified. Writes into the ext4 image with debugfs: no root, no loop mount.
# Needs: e2fsprogs (debugfs, e2fsck), pigz or gzip, md5sum, ~11 GB free in the output dir.
set -euo pipefail

die() { echo "error: $*" >&2; exit 1; }
usage() { sed -n '2,4p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-1}"; }

IN="" KEY="" OUTDIR="" KEEP_IMG=0
while [ $# -gt 0 ]; do
    case "$1" in
        -o) OUTDIR=${2:?-o needs a directory}; shift 2 ;;
        --keep-img) KEEP_IMG=1; shift ;;
        -h|--help) usage 0 ;;
        -*) die "unknown option $1" ;;
        *) if [ -z "$IN" ]; then IN=$1; elif [ -z "$KEY" ]; then KEY=$1; else die "too many arguments"; fi; shift ;;
    esac
done
[ -n "$IN" ] && [ -n "$KEY" ] || usage
[ -f "$IN" ] || die "no such file: $IN"

KEY=$(printf '%s' "$KEY" | tr -d ' :-' | tr 'A-F' 'a-f')
[[ "$KEY" =~ ^[0-9a-f]{32}$ ]] || die "the key must be 32 hex characters (16 bytes), got '$KEY'"

for t in debugfs e2fsck md5sum; do
    command -v "$t" >/dev/null || [ -x "/sbin/$t" ] || [ -x "/usr/sbin/$t" ] || die "$t not found (install e2fsprogs / coreutils)"
done
PATH=$PATH:/sbin:/usr/sbin
ZIP=$(command -v pigz || command -v gzip) || die "pigz or gzip not found"

# ---- output name: no_aes_key -> aes_<key>; else add _aes_<key> before _vN / .img --------------
base=$(basename "$IN"); base=${base%.gz}; base=${base%.img}
[[ "$base" =~ ^(.*_v[0-9]+)_[0-9a-f]{8}$ ]] && base=${BASH_REMATCH[1]}   # drop the input's md5 tag
if [[ "$base" == *no_aes_key* ]]; then
    name=${base/no_aes_key/aes_$KEY}
elif [[ "$base" =~ ^(.*)_aes_[0-9a-f]{32}(.*)$ ]]; then
    name="${BASH_REMATCH[1]}_aes_${KEY}${BASH_REMATCH[2]}"          # re-baking a baked image
elif [[ "$base" =~ ^(.*)(_v[0-9]+)$ ]]; then
    name="${BASH_REMATCH[1]}_aes_${KEY}${BASH_REMATCH[2]}"
else
    name="${base}_aes_${KEY}"
fi
OUTDIR=${OUTDIR:-$(dirname "$IN")}
mkdir -p "$OUTDIR"
shopt -s nullglob; prev=("$OUTDIR/${name}"_????????.img.gz); shopt -u nullglob
[ ${#prev[@]} -eq 0 ] || die "${prev[0]} already exists (same image + key)"

TMPD=$(mktemp -d); WORK="$OUTDIR/$name.img.part"; GZP="$OUTDIR/$name.img.gz.part"
cleanup() { rm -rf "$TMPD"; rm -f "$WORK" "$GZP"; }
trap cleanup EXIT

echo "input : $IN"
echo "key   : $KEY"
echo "output: $OUTDIR/${name}_<md5>.img.gz"

# ---- working copy -------------------------------------------------------------------------------
echo "== unpacking a working copy =="
case "$IN" in
    *.gz) "$ZIP" -dc "$IN" > "$WORK" ;;
    *)    cp --sparse=always "$IN" "$WORK" ;;
esac
debugfs -R "stats" "$WORK" 2>/dev/null | grep -q "Filesystem magic number:  0xEF53" \
    || die "$IN is not an ext4 rootfs image"
debugfs -R "stat /unitree/etc" "$WORK" 2>/dev/null | grep -q "Type: directory" \
    || die "no /unitree/etc in this image: not a Unitree rootfs?"

# ---- write /unitree/etc/key/aes_key.bin (16 raw bytes, root:root 0664 like btgatt-server) --------
printf '%s' "$KEY" | xxd -r -p > "$TMPD/aes_key.bin" 2>/dev/null \
    || printf "$(printf '%s' "$KEY" | sed 's/../\\x&/g')" > "$TMPD/aes_key.bin"
[ "$(stat -c %s "$TMPD/aes_key.bin")" = 16 ] || die "internal: key file is not 16 bytes"

{
    if ! debugfs -R "stat /unitree/etc/key" "$WORK" 2>/dev/null | grep -q "Type: directory"; then
        echo "mkdir /unitree/etc/key"
        echo "set_inode_field /unitree/etc/key uid 0"
        echo "set_inode_field /unitree/etc/key gid 0"
        echo "set_inode_field /unitree/etc/key mode 040775"
    fi
    if debugfs -R "stat /unitree/etc/key/aes_key.bin" "$WORK" 2>/dev/null | grep -q "Type: regular"; then
        old=$(debugfs -R "dump /unitree/etc/key/aes_key.bin $TMPD/old.bin" "$WORK" >/dev/null 2>&1; xxd -p "$TMPD/old.bin" 2>/dev/null | tr -d '\n')
        echo "note: the image already has a key (${old:-unreadable}); replacing it" >&2
        echo "rm /unitree/etc/key/aes_key.bin"
    fi
    echo "cd /unitree/etc/key"
    echo "write $TMPD/aes_key.bin aes_key.bin"
    echo "set_inode_field aes_key.bin uid 0"
    echo "set_inode_field aes_key.bin gid 0"
    echo "set_inode_field aes_key.bin mode 0100664"
} > "$TMPD/cmds"
echo "== baking the key =="
debugfs -w -f "$TMPD/cmds" "$WORK" >/dev/null 2>"$TMPD/dbg.err" || { cat "$TMPD/dbg.err" >&2; die "debugfs failed"; }

# ---- verify ----------------------------------------------------------------------------------------
debugfs -R "dump /unitree/etc/key/aes_key.bin $TMPD/check.bin" "$WORK" >/dev/null 2>&1
cmp -s "$TMPD/aes_key.bin" "$TMPD/check.bin" || die "read-back of the baked key does not match"
debugfs -R "stat /unitree/etc/key/aes_key.bin" "$WORK" 2>/dev/null | grep -qE "Mode: +0664" || die "key file mode is not 0664"
e2fsck -fn "$WORK" >"$TMPD/fsck.log" 2>&1 || { cat "$TMPD/fsck.log" >&2; die "e2fsck found problems in the baked image"; }
echo "verified: key reads back, mode 0664 root:root, e2fsck clean"

# ---- pack ------------------------------------------------------------------------------------------
echo "== compressing (a few minutes) =="
"$ZIP" -c "$WORK" > "$GZP"
sum=$(md5sum < "$GZP" | cut -d' ' -f1)
final="${name}_${sum:0:8}"
mv "$GZP" "$OUTDIR/$final.img.gz"
echo "$sum  $final.img.gz" > "$OUTDIR/$final.img.gz.md5"
cat "$OUTDIR/$final.img.gz.md5"
if [ "$KEEP_IMG" = 1 ]; then mv "$WORK" "$OUTDIR/$final.img"; echo "raw image: $OUTDIR/$final.img"; fi
echo "done: $OUTDIR/$final.img.gz"
