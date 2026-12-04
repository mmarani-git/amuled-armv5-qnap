#!/bin/sh
# Experimental build host only; output must be independently audited.
set -eu

if [ "$#" -ne 3 ]; then
	echo "Usage: sh $0 QNAP_SYSROOT GCC_SOURCE NEW_OUTPUT_DIRECTORY" >&2
	exit 2
fi
sysroot=$(realpath "$1")
source=$(realpath "$2")
if [ ! -f "$sysroot/usr/include/stdio.h" ] || [ ! -f "$sysroot/usr/lib/crt1.o" ] ||
   [ ! -f "$source/libstdc++-v3/configure" ] || [ ! -f "$source/libgcc/gthr-posix.h" ]; then
	echo "QNAP sysroot or GCC source tree is incomplete" >&2
	exit 1
fi
mkdir -- "$3"
output=$(realpath "$3")
mkdir "$output/build" "$output/thread-headers"
cp "$source/libgcc/gthr-posix.h" "$output/thread-headers/gthr-default.h"

podman run --rm --network=none --userns=keep-id \
	-v "$sysroot:/sdk:ro" -v "$source:/source:ro" \
	-v "$output/thread-headers:/libgcc:ro" -v "$output/build:/build:rw" \
	localhost/amuled-ts212-buildhost sh -ec '
		export CC="arm-linux-gnueabi-gcc --sysroot=/sdk -B/sdk/usr/lib/ -B/sdk/lib/ -march=armv5te -mfloat-abi=soft -nostdinc -isystem /usr/lib/gcc-cross/arm-linux-gnueabi/14/include -isystem /sdk/usr/include"
		export CXX="$CC" CFLAGS="-O2 -fgnu89-inline" CXXFLAGS="-O2 -fno-gnu-unique"
		/source/libstdc++-v3/configure --host=arm-linux-gnueabi --build=x86_64-pc-linux-gnu \
			--prefix=/usr --disable-multilib --disable-nls --disable-libstdcxx-pch \
			--enable-libstdcxx-threads --with-gxx-include-dir=/usr/include/c++/14.2.0
		grep -q "^#define _GLIBCXX_HAS_GTHREADS 1" /build/include/arm-linux-gnueabi/bits/c++config.h
		make -j2
		if readelf --dyn-syms --wide /build/src/.libs/libstdc++.so.6.0.33 | grep -q " UNIQUE "; then
			echo "Unsupported GNU unique symbols remain" >&2
			exit 1
		fi
		readelf -h -A -d --version-info /build/src/.libs/libstdc++.so.6.0.33 > /build/elf-report.txt
		sha256sum /build/src/.libs/libstdc++.so.6.0.33
	'
echo "Experimental runtime built; audit $output/build/elf-report.txt and its complete dependency closure."
