#!/bin/sh
# Cross-build the daemon using the previously prepared TS-212 dependency tree.
set -eu

if [ "$#" -ne 2 ]; then
	echo "Usage: sh $0 DEPENDENCY_ROOT BUILD_DIRECTORY" >&2
	exit 2
fi

src=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
deps=$(realpath -e -- "$1")
[ -d "$deps" ] || { echo "Dependency root is not a directory: $deps" >&2; exit 1; }

for path in \
	qnap-sdk-extract/opt/cross-project/arm/marvell/arm-none-linux-gnueabi/libc/usr/include/stdio.h \
	libstdcxx-threaded-v3/stage/usr/lib/libstdc++.so.6 \
	wx-arm-build-v4/stage/target/wx/lib/wx/config/arm-linux-gnueabi-base-unicode-static-3.2 \
	cryptopp-target/lib/libcrypto++.a \
	zlib-arm-build/libz.a zlib-source/zlib-1.4/zlib.h \
	nas-abi/libgcc_s.so.1 libatomic-arm-build-v2/.libs/libatomic.so.1 \
	curl-source/curl-8.23.0/include/curl/curl.h curl-arm-build-v2/lib/libcurl.a \
	openssl-arm-build-v2/stage/target pcre2-arm-build \
	boost-target-headers/cmake/BoostConfig.cmake \
	maxminddb-arm-build/stage/target/maxminddb/lib/libmaxminddb.a; do
	if [ ! -e "$deps/$path" ]; then
		echo "Missing target dependency: $deps/$path" >&2
		exit 1
	fi
done

wx_config=$deps/wx-arm-build-v4/stage/target/wx/bin/wx-config
if [ ! -e "$wx_config" ] && [ ! -L "$wx_config" ]; then
	echo "Missing target dependency: $wx_config" >&2
	exit 1
fi

if [ ! -d "$2" ]; then
	mkdir -- "$2"
fi
build=$(realpath -e -- "$2")
marker=$build/.ts212-build-inputs
if [ -f "$marker" ]; then
	if [ "$(cat "$marker")" != "$(printf '%s\n%s' "$src" "$deps")" ]; then
		echo "Build directory belongs to a different source or dependency tree: $build" >&2
		exit 1
	fi
elif [ -z "$(ls -A -- "$build")" ]; then
	printf '%s\n%s\n' "$src" "$deps" > "$marker"
else
	echo "Use a new or empty build directory: $build" >&2
	exit 1
fi

image=${TS212_BUILD_IMAGE:-localhost/amuled-ts212-buildhost}
exec nice -n 19 ionice -c 3 podman run --rm --network=none --userns=keep-id \
	-v "$src:/src:ro" -v "$build:/build:rw" \
	-v "$deps/qnap-sdk-extract/opt/cross-project/arm/marvell/arm-none-linux-gnueabi/libc:/sdk:ro" \
	-v "$deps/libstdcxx-threaded-v3/stage/usr:/runtime:ro" \
	-v "$deps/wx-arm-build-v4/stage/target:/target:ro" \
	-v "$deps/cryptopp-target:/crypto:ro" \
	-v "$deps/zlib-arm-build:/zbuild:ro" \
	-v "$deps/zlib-source/zlib-1.4:/zsource:ro" \
	-v "$deps/nas-abi:/nasgcc:ro" \
	-v "$deps/libatomic-arm-build-v2/.libs:/atomic:ro" \
	-v "$deps/curl-source/curl-8.23.0:/curlsrc:ro" \
	-v "$deps/curl-arm-build-v2:/curlbuild:ro" \
	-v "$deps/openssl-arm-build-v2/stage/target:/ssl:ro" \
	-v "$deps/pcre2-arm-build:/pcrebuild:ro" \
	-v "$deps/boost-target-headers:/boost:ro" \
	-v "$deps/maxminddb-arm-build/stage/target/maxminddb:/maxminddb:ro" \
	"$image" sh -ec '
		cmake -S /src -B /build -G Ninja \
			-DCMAKE_TOOLCHAIN_FILE=/src/packaging/ts212/experimental-toolchain.cmake \
			-DCMAKE_BUILD_TYPE=Release -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
			-DBUILD_MONOLITHIC=OFF -DBUILD_DAEMON=ON -DBUILD_ED2K=OFF \
			-DBUILD_AMULECMD=OFF -DBUILD_REMOTEGUI=OFF -DBUILD_AMULEAPI=OFF \
			-DBUILD_TESTING=OFF -DBUILD_ALC=OFF -DBUILD_ALCC=OFF \
			-DBUILD_CAS=OFF -DBUILD_WXCAS=OFF -DBUILD_FILEVIEW=OFF \
			-DENABLE_NLS=OFF -DENABLE_IP2COUNTRY=ON -DENABLE_UPNP=OFF \
			-DENABLE_BFD=OFF -DENABLE_MEDIA_PROBE=OFF -DENABLE_VERSION_CHECK=OFF \
			-DENABLE_IPV6=OFF -DENABLE_MMAP=ON -DENABLE_UTP=OFF -DENABLE_QUIC=OFF \
			-DENABLE_KAD_NODE_PROTECTION=OFF -DENABLE_NATT_SERVER_COORDINATION=OFF \
			-DDOWNLOAD_AND_BUILD_DEPS=OFF -DwxWidgets_USE_STATIC=ON \
			-DwxWidgets_USE_DEBUG=OFF -DwxWidgets_CONFIG_EXECUTABLE=/target/wx/bin/wx-config \
			-DBoost_DIR=/boost/cmake \
			-DCRYPTOPP_INCLUDE_DIR=/crypto/include -DCRYPTOPP_LIBRARY=/crypto/lib/libcrypto++.a \
			-DCURL_INCLUDE_DIR=/curlsrc/include -DCURL_LIBRARY=/curlbuild/lib/libcurl.a \
			-DZLIB_INCLUDE_DIR=/zsource -DZLIB_LIBRARY=/zbuild/libz.a \
			-DMAXMINDDB_INCLUDE_DIR=/maxminddb/include \
			-DMAXMINDDB_LIB=/maxminddb/lib/libmaxminddb.a
		cmake --build /build --target amuled --parallel 1
	'
