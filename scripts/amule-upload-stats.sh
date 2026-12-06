#!/bin/sh
# Parse aMule's known.met (no EC, daemon not needed) and write a CSV of per-file upload stats.
# Runs on busybox-class systems: needs sh, python 2.7+ (or 3), date, cp, mkdir.
#
# Usage: amule-upload-stats.sh [--output-path DIR] [--output-filename NAME] [--met-path FILE]
#   --output-path      directory for the CSV (default /share/DatiCondivisi, created if missing)
#   --output-filename  CSV name (default amule-upload-stats-<YYYYMMDD-HHMMSS>.csv)
#   --met-path         known.met to parse (default: /mnt/HDA_ROOT/.config/aMuleTS212-runtime/config/known.met, else first found in $AMULE_CONFIG_DIR, ~/.aMule,
#                      /share/*/.aMule, /share/*/.qpkg/*/.aMule, /root/.aMule, /etc/amule)
#
# Columns: file_name, file_size, total_uploaded_bytes, requests, accepted_requests,
# last_uploaded_utc, shared_since_utc. Only files with uploaded bytes > 0 are listed.
# Distinct-client counts and current uploaders are not stored in known.met, so they are not
# reported; requests/accepted_requests are the persisted all-time counters.

set -eu

out_dir=/share/DatiCondivisi
out_name=
met=

die() {
	echo "amule-upload-stats: $*" >&2
	exit 1
}

while [ $# -gt 0 ]; do
	case $1 in
	--output-path | --output-filename | --met-path)
		[ $# -ge 2 ] || die "missing value for $1"
		case $1 in
		--output-path) out_dir=$2 ;;
		--output-filename) out_name=$2 ;;
		--met-path) met=$2 ;;
		esac
		shift 2
		;;
	--output-path=*) out_dir=${1#*=}; shift ;;
	--output-filename=*) out_name=${1#*=}; shift ;;
	--met-path=*) met=${1#*=}; shift ;;
	-h | --help)
		sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
		exit 0
		;;
	*) die "unknown argument: $1" ;;
	esac
done

if [ -z "$met" ] && [ -f /mnt/HDA_ROOT/.config/aMuleTS212-runtime/config/known.met ]; then
	met=/mnt/HDA_ROOT/.config/aMuleTS212-runtime/config/known.met
fi
if [ -z "$met" ]; then
	for c in "${AMULE_CONFIG_DIR:-}" "${HOME:-/root}/.aMule" /share/*/.aMule \
		/share/*/.qpkg/*/.aMule /root/.aMule /etc/amule; do
		if [ -n "$c" ] && [ -f "$c/known.met" ]; then
			met=$c/known.met
			break
		fi
	done
fi
[ -n "$met" ] || die "known.met not found; use --met-path"
[ -f "$met" ] || die "no such file: $met"

[ -n "$out_name" ] || out_name=amule-upload-stats-$(date +%Y%m%d-%H%M%S).csv
case $out_name in */*) die "--output-filename must not contain '/'" ;; esac
mkdir -p "$out_dir" || die "cannot create $out_dir"
out_abs=$(cd "$out_dir" && pwd)/$out_name

for c in python python2.7 python2 python3 /usr/local/bin/python2.7 /usr/local/bin/python \
	/opt/bin/python2.7 /opt/bin/python; do
	if command -v "$c" >/dev/null 2>&1; then
		py=$c
		break
	fi
done
[ -n "${py:-}" ] || die "python not found in PATH or /usr/local/bin, /opt/bin"

# Parse a snapshot: the daemon may rewrite known.met while we read.
tmp=$(mktemp -d "${TMPDIR:-/tmp}/amule-stats.XXXXXX" 2>/dev/null) || tmp=/tmp/amule-stats.$$
mkdir -p "$tmp"
trap 'rm -rf "$tmp"' EXIT INT TERM
cp "$met" "$tmp/known.met" || die "cannot read $met"

MET="$tmp/known.met" OUT="$tmp/out.csv" "$py" - <<'PYEOF' || die "failed to parse $met"
import os, struct, sys, time

class Trunc(Exception):
    pass

data = open(os.environ["MET"], "rb").read()
pos = 0

def take(n):
    global pos
    if pos + n > len(data):
        raise Trunc()
    b = data[pos:pos + n]
    pos += n
    return b

def u8():
    return ord(take(1))

def u16():
    return struct.unpack("<H", take(2))[0]

def u32():
    return struct.unpack("<I", take(4))[0]

def u64():
    return struct.unpack("<Q", take(8))[0]

def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t > 0 else ""

def csv(b):
    s = b.decode("utf-8", "replace").replace("\x00", "")
    s = "".join(ch if ord(ch) >= 32 and ord(ch) != 127 else " " for ch in s)
    return '"' + s.replace('"', '""') + '"'

def fail(msg):
    sys.stderr.write("amule-upload-stats: %s\n" % msg)
    sys.exit(1)

try:
    ver = u8()
    if ver not in (0x0E, 0x0F):
        fail("not a known.met (bad header byte %d)" % ver)
    recs = u32()
    rows = []
    for r in range(recs):
        take(4 + 16)
        take(16 * u16())
        name = None
        v = dict.fromkeys((2, 0x3A, 0x50, 0x54, 0x51, 0x52, 0x55, 0x56), 0)
        for _ in range(u32()):
            t = u8()
            tid = -1
            if t & 0x80:
                t &= 0x7F
                tid = u8()
            else:
                l = u16()
                if l == 1:
                    tid = u8()
                else:
                    take(l)
            val = None
            if t == 2:
                val = take(u16())
            elif t == 3:
                val = u32()
            elif t == 0x0B:
                val = u64()
            elif t == 8:
                val = u16()
            elif t == 9:
                val = u8()
            elif t == 4:
                take(4)
            elif t == 5:
                take(1)
            elif t == 1:
                take(16)
            elif t == 6:
                take(u16() // 8 + 1)
            elif t == 7:
                take(u32())
            elif t == 0x0A:
                take(u8())
            elif 0x11 <= t <= 0x20:
                val = take(t - 0x10)
            else:
                fail("unknown tag type %d in record %d" % (t, r + 1))
            if tid == 1 and name is None and isinstance(val, bytes) and not isinstance(val, int):
                if val.startswith(b"\xef\xbb\xbf"):
                    val = val[3:]
                name = val
            elif tid in v and isinstance(val, (int, long) if sys.version_info[0] < 3 else int):
                v[tid] = val
        up = v[0x50] + (v[0x54] << 32)
        if up > 0:
            rows.append('%s,%d,%d,%d,%d,%s,%s' % (csv(name or b""), v[2] + (v[0x3A] << 32), up,
                        v[0x51], v[0x52], iso(v[0x55]), iso(v[0x56])))
except Trunc:
    fail("unexpected end of known.met (truncated or corrupt)")

f = open(os.environ["OUT"], "wb")
f.write(("file_name,file_size,total_uploaded_bytes,requests,accepted_requests,"
         "last_uploaded_utc,shared_since_utc\n" + "".join(x + "\n" for x in rows)).encode("utf-8"))
f.close()
open(os.environ["OUT"] + ".count", "w").write("%d\n" % len(rows))
PYEOF
[ -f "$tmp/out.csv.count" ] || die "failed to parse $met"
count=$(cat "$tmp/out.csv.count")
cp "$tmp/out.csv" "$out_abs" || die "cannot write $out_abs"
echo "Stats about $count files produced. File saved to $out_abs"
