#!/bin/sh
set -eu

PATH=/sbin:/bin:/usr/sbin:/usr/bin
export PATH
unset LD_PRELOAD LD_LIBRARY_PATH

base=/mnt/HDA_ROOT/.qpkg/aMuleTS212
state=/mnt/HDA_ROOT/.config/aMuleTS212
stop_timeout=300
boot_id=$(cat /proc/sys/kernel/random/boot_id)
case "$boot_id" in
	''|*[!0-9a-f-]*) echo "Cannot determine system boot ID" >&2; exit 1 ;;
esac
pidfile=$state/amuled.$boot_id.pid
lock=$state/service.$boot_id.lock

if [ "${1:-}" = restart ]; then
	"$0" stop
	exec "$0" start
fi

if [ ! -d "$state" ]; then
	echo "Missing protected service state: $state" >&2
	exit 1
fi
if ! mkdir "$lock" 2>/dev/null; then
	echo "Service control is locked: $lock" >&2
	exit 1
fi
trap 'rmdir "$lock"' EXIT
trap 'exit 1' HUP INT TERM

running_pid() {
	[ -f "$pidfile" ] || return 1
	pid=$(cat "$pidfile")
	case "$pid" in
		''|*[!0-9]*) echo "Invalid service PID" >&2; exit 1 ;;
	esac
	kill -0 "$pid" 2>/dev/null || return 1
	exe=$("$base/bin/run-as-amuled" /usr/bin/readlink "/proc/$pid/exe") || {
		echo "Cannot inspect service PID $pid" >&2
		exit 1
	}
	if [ "$exe" != "$base/bin/amuled" ]; then
		echo "Service PID $pid belongs to another program" >&2
		exit 1
	fi
	return 0
}

case "${1:-}" in
	start)
		enabled=$(/sbin/getcfg aMuleTS212 Enable -u -d FALSE -f /etc/config/qpkg.conf) || {
			echo "Cannot read QPKG service status" >&2
			exit 1
		}
		if [ "$enabled" != TRUE ]; then
			echo "aMuleTS212 is disabled"
			exit 1
		fi
		if running_pid; then
			echo "aMule is already running (pid $pid)"
			exit 0
		fi
		/usr/local/bin/python "$base/setup-state.py" startup || {
			echo "Cannot initialize or validate package storage" >&2
			exit 1
		}
		runtime=$(/usr/local/bin/python "$base/storage.py" root) || {
			echo "Cannot validate package storage" >&2
			exit 1
		}
		data=$runtime
		rm -f "$pidfile"
		(
			trap '' HUP
			HOME=$runtime/home
			LD_LIBRARY_PATH=$base/lib
			AMULE_CURL_CA_BUNDLE=$base/certs/ca-certificates.crt
			export HOME LD_LIBRARY_PATH AMULE_CURL_CA_BUNDLE
			exec "$base/bin/run-as-amuled" /bin/sh -c '
				umask 077
				[ -f "$2/amule.conf" ] && [ -d "$HOME" ] || {
					echo "aMule data has not been initialized" >&2
					exit 1
				}
				exec "$1" --config-dir="$2" --log-stdout --disable-fatal >> "$3" 2>&1
			' sh "$base/bin/amuled" "$runtime/config" "$data/logs/amuled.log"
		) </dev/null &
		pid=$!
		printf '%s\n' "$pid" > "$pidfile"
		tries=0
		while ! "$base/bin/run-as-amuled" /usr/local/bin/python "$base/check-ec.py" "$pid"; do
			if ! kill -0 "$pid" 2>/dev/null; then
				rm -f "$pidfile"
				echo "aMule exited during startup; inspect service output and $data/logs/amuled.log" >&2
				exit 1
			fi
			if [ "$tries" -ge 600 ]; then
				echo "aMule did not open EC on all IPv4 interfaces at port 48072" >&2
				"$base/bin/run-as-amuled" /bin/kill -INT "$pid" ||
					echo "Could not stop the failed aMule process (pid $pid)" >&2
				exit 1
			fi
			sleep 1
			tries=$((tries + 1))
		done
		if ! running_pid; then
			rm -f "$pidfile"
			echo "aMule exited during startup" >&2
			exit 1
		fi
		echo "aMule started (pid $pid)"
		;;
	stop)
		if ! running_pid; then
			rm -f "$pidfile"
			echo "aMule is not running"
			exit 0
		fi
		"$base/bin/run-as-amuled" /bin/kill -INT "$pid"
		tries=0
		while kill -0 "$pid" 2>/dev/null && [ "$tries" -lt "$stop_timeout" ]; do
			sleep 1
			tries=$((tries + 1))
		done
		if kill -0 "$pid" 2>/dev/null; then
			echo "aMule did not stop; PID file retained" >&2
			exit 1
		fi
		rm -f "$pidfile"
		echo "aMule stopped"
		;;
	remove)
		;;
	*)
		echo "Usage: $0 {start|stop|restart|remove}" >&2
		exit 2
		;;
esac
