#!/bin/sh
# Build-host only: private static GeoIP library, no NAS installation.
set -eu
if [ "$#" -ne 3 ]; then
	echo "Usage: sh $0 QNAP_SYSROOT LIBMAXMINDDB_1.14.1_SOURCE NEW_OUTPUT_DIRECTORY" >&2
	exit 2
fi
sysroot=$(realpath "$1")
source=$(realpath "$2")
[ -f "$sysroot/usr/include/stdio.h" ] &&
	grep -q 'VERSION 1.14.1' "$source/CMakeLists.txt" || {
	echo "Expected the QNAP development sysroot and libmaxminddb 1.14.1 source" >&2
	exit 1
}
mkdir -- "$3"
output=$(realpath "$3")
nice -n 19 ionice -c 3 podman run --rm --network=none --userns=keep-id \
	-v "$sysroot:/sdk:ro" -v "$source:/source:ro" -v "$output:/build:rw" \
	localhost/amuled-ts212-buildhost sh -ec '
		cmake -S /source -B /build -G Ninja \
			-DCMAKE_SYSTEM_NAME=Linux -DCMAKE_SYSTEM_PROCESSOR=arm \
			-DCMAKE_C_COMPILER=arm-linux-gnueabi-gcc -DCMAKE_SYSROOT=/sdk \
			-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY \
			-DCMAKE_C_FLAGS="-B/sdk/usr/lib/ -B/sdk/lib/ -march=armv5te -mfloat-abi=soft -fgnu89-inline -nostdinc -isystem /usr/lib/gcc-cross/arm-linux-gnueabi/14/include -isystem /sdk/usr/include" \
			-DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/target/maxminddb \
			-DBUILD_SHARED_LIBS=OFF -DBUILD_TESTING=OFF -DMAXMINDDB_BUILD_BINARIES=OFF
		cmake --build /build --parallel 1
		DESTDIR=/build/stage cmake --install /build
		readelf -h -A /build/libmaxminddb.a > /build/elf-report.txt
		sha256sum /build/libmaxminddb.a
	'
