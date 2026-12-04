#!/bin/sh
# WSL build host only. No target installation or NAS access.
set -eu
if [ "$#" -ne 3 ]; then
	echo "Usage: sh $0 QNAP_SYSROOT ZLIB_1.4_SOURCE NEW_OUTPUT_DIRECTORY" >&2
	exit 2
fi
sysroot=$(realpath "$1")
source=$(realpath "$2")
if [ ! -f "$sysroot/usr/include/stdio.h" ] || [ ! -f "$source/CMakeLists.txt" ] ||
   ! grep -q '^#define ZLIB_VERSION "1.4"' "$source/zlib.h"; then
	echo "Expected the QNAP development sysroot and zlib 1.4 source" >&2
	exit 1
fi
mkdir -- "$3"
output=$(realpath "$3")
podman run --rm --network=none --userns=keep-id \
	-v "$sysroot:/sdk:ro" -v "$source:/source:ro" -v "$output:/build:rw" \
	localhost/amuled-ts212-buildhost sh -ec '
		cmake -S /source -B /build -G Ninja -DCMAKE_SYSTEM_NAME=Linux \
			-DCMAKE_SYSTEM_PROCESSOR=arm -DCMAKE_C_COMPILER=arm-linux-gnueabi-gcc \
			-DCMAKE_SYSROOT=/sdk -DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY \
			-DCMAKE_C_FLAGS="-B/sdk/usr/lib/ -B/sdk/lib/ -march=armv5te -mfloat-abi=soft -fgnu89-inline -nostdinc -isystem /usr/lib/gcc-cross/arm-linux-gnueabi/14/include -isystem /sdk/usr/include" \
			-DCMAKE_BUILD_TYPE=Release -DZLIB_BUILD_TESTING=OFF
		cmake --build /build --parallel 2
		readelf -h -A -d --version-info /build/libz.so.1.4 > /build/elf-report.txt
		sha256sum /build/libz.so.1.4
	'
echo "Experimental build only; inspect $output/elf-report.txt before use."
