#!/bin/sh
# Build a C-only ABI probe on the host. This does not deploy or run on a NAS.
set -eu

if [ "$#" -ne 2 ]; then
	echo "Usage: sh $0 QNAP_SYSROOT NEW_OUTPUT_DIRECTORY" >&2
	exit 2
fi

sysroot=$(realpath "$1")
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ ! -f "$sysroot/usr/include/stdio.h" ] || [ ! -f "$sysroot/usr/lib/crt1.o" ]; then
	echo "Not a QNAP libc development sysroot: $sysroot" >&2
	exit 1
fi
# Refuse existing paths rather than overwriting any build or user files.
mkdir -- "$2"
output=$(realpath "$2")

podman run --rm --network=none --userns=keep-id \
	-v "$sysroot:/sdk:ro" -v "$source_dir/abi-probe.c:/probe.c:ro" \
	-v "$output:/build:rw" localhost/amuled-ts212-buildhost sh -ec '
		arm-linux-gnueabi-gcc -v --sysroot=/sdk -B/sdk/usr/lib/ -B/sdk/lib/ \
			-march=armv5te -mfloat-abi=soft -no-pie -nostdinc \
			-isystem "$(arm-linux-gnueabi-gcc -print-file-name=include)" \
			-isystem /sdk/usr/include /probe.c -Wl,-t -o /build/probe \
			> /build/build.log 2>&1 || { cat /build/build.log >&2; exit 1; }
		readelf -h -A -l -d --version-info /build/probe > /build/elf-report.txt
		sha256sum /build/probe
	'

echo "Inspect $output/elf-report.txt and $output/build.log before any NAS test."
