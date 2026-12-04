#!/bin/sh
set -eu

base=$(CDPATH= cd "$(dirname "$0")" && pwd)
pid_file=$base/run/amuled.pid
log_file=$base/log/amuled.log

if [ ! -x "$base/bin/amuled" ] || [ ! -f "$base/config/amule.conf" ]; then
	printf '%s\n' "Private bundle is not configured; run configure-private.sh first." >&2
	exit 1
fi

mkdir -p "$base/run" "$base/log" "$base/home"
umask 077

if [ -f "$pid_file" ]; then
	pid=$(cat "$pid_file")
	case "$pid" in
		''|*[!0-9]*)
			printf '%s\n' "Invalid PID file: $pid_file" >&2
			exit 1
			;;
	esac
	if kill -0 "$pid" 2>/dev/null; then
		cmdline=$(tr '\000' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
		case "$cmdline" in
			*"$base/bin/amuled"*)
				printf 'amuled is already running (pid %s)\n' "$pid"
				exit 0
				;;
			*)
				printf '%s\n' "PID file points to another process; refusing to continue." >&2
				exit 1
				;;
		esac
	fi
	rm -f "$pid_file"
fi

(
	trap '' HUP
	export HOME=$base/home
	export LD_LIBRARY_PATH=$base/lib
	export AMULE_CURL_CA_BUNDLE=$base/certs/ca-certificates.crt
	exec "$base/bin/amuled" --config-dir="$base/config" --log-stdout --disable-fatal
) </dev/null >> "$log_file" 2>&1 &
pid=$!
printf '%s\n' "$pid" > "$pid_file"
sleep 2
if ! kill -0 "$pid" 2>/dev/null; then
	rm -f "$pid_file"
	cat "$log_file" >&2
	exit 1
fi
printf 'amuled started (pid %s); log: %s\n' "$pid" "$log_file"
