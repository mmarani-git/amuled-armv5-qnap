#!/bin/sh
set -eu

base=$(CDPATH= cd "$(dirname "$0")" && pwd)
pid_file=$base/run/amuled.pid

if [ ! -f "$pid_file" ]; then
	printf '%s\n' "No private amuled PID file exists."
	exit 0
fi

pid=$(cat "$pid_file")
case "$pid" in
	''|*[!0-9]*)
		printf '%s\n' "Invalid PID file: $pid_file" >&2
		exit 1
		;;
esac
if ! kill -0 "$pid" 2>/dev/null; then
	rm -f "$pid_file"
	printf '%s\n' "Removed stale PID file."
	exit 0
fi

cmdline=$(tr '\000' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
case "$cmdline" in
	*"$base/bin/amuled"*) ;;
	*)
		printf '%s\n' "PID file points to another process; refusing to signal it." >&2
		exit 1
		;;
esac

kill -INT "$pid"
tries=0
while kill -0 "$pid" 2>/dev/null && [ "$tries" -lt 15 ]; do
	sleep 1
	tries=$((tries + 1))
done
if kill -0 "$pid" 2>/dev/null; then
	printf '%s\n' "amuled did not stop within 15 seconds; PID file retained." >&2
	exit 1
fi
rm -f "$pid_file"
printf '%s\n' "amuled stopped cleanly."
