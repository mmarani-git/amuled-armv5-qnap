#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
	echo "Usage: sh $0 BUILD_ROOT NEW_OUTPUT_DIRECTORY" >&2
	exit 2
fi

build_root=$(realpath "$1")
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mkdir -- "$2"
output=$(realpath "$2")
sysroot="$build_root/qnap-sdk-extract/opt/cross-project/arm/marvell/arm-none-linux-gnueabi/libc"

podman run --rm --network=none --userns=keep-id \
	-v "$sysroot:/sdk:ro" \
	-v "$build_root/curl-source/curl-8.23.0:/curlsrc:ro" \
	-v "$build_root/curl-arm-build-v2:/curlbuild:ro" \
	-v "$build_root/openssl-arm-build-v2/stage/target:/ssl:ro" \
	-v "$build_root/zlib-arm-build:/zbuild:ro" \
	-v "$build_root/libatomic-arm-build-v2/.libs:/atomic:ro" \
	-v "$build_root/nas-abi:/nasgcc:ro" \
	-v "$source_dir/curl-tls-probe.c:/probe.c:ro" \
	-v "$output:/test:rw" \
	localhost/amuled-ts212-emulator sh -ec '
		arm-linux-gnueabi-gcc --sysroot=/sdk -B/sdk/usr/lib/ -B/sdk/lib/ -B/nasgcc/ \
			-march=armv5te -mfloat-abi=soft -no-pie -nostdinc \
			-isystem "$(arm-linux-gnueabi-gcc -print-file-name=include)" \
			-isystem /sdk/usr/include -I/curlsrc/include -I/curlbuild/lib -I/ssl/include \
			/probe.c -Wl,-rpath-link,/sdk/lib -Wl,-rpath-link,/nasgcc \
			-Wl,-rpath-link,/atomic -Wl,--start-group /curlbuild/lib/libcurl.a \
			/ssl/lib/libssl.a /ssl/lib/libcrypto.a /zbuild/libz.a \
			-L/atomic -l:libatomic.so.1 -Wl,--end-group -ldl -lpthread -lrt -lm \
			-o /test/curl-tls-probe
		readelf -h -l -d --version-info /test/curl-tls-probe > /test/elf-report.txt

		tmp=$(mktemp -d)
		server_pid=
		cleanup() {
			if [ -n "$server_pid" ]; then
				kill "$server_pid" 2>/dev/null || true
				wait "$server_pid" 2>/dev/null || true
			fi
		}
		trap cleanup EXIT HUP INT TERM

		openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
			-keyout "$tmp/ca.key" -out "$tmp/ca.pem" \
			-subj "/CN=aMule local TLS test CA" \
			-addext "basicConstraints=critical,CA:TRUE" \
			-addext "keyUsage=critical,keyCertSign,cRLSign"
		openssl req -new -newkey rsa:2048 -nodes \
			-keyout "$tmp/server.key" -out "$tmp/server.csr" \
			-subj "/CN=localhost"
		printf "subjectAltName=DNS:localhost\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n" > "$tmp/server.ext"
		openssl x509 -req -days 1 -in "$tmp/server.csr" \
			-CA "$tmp/ca.pem" -CAkey "$tmp/ca.key" -CAcreateserial \
			-extfile "$tmp/server.ext" -out "$tmp/server.pem"
		mkdir "$tmp/ca-dir" "$tmp/untrusted-dir"
		cp "$tmp/ca.pem" "$tmp/ca-dir/test-root.pem"
		openssl rehash "$tmp/ca-dir"
		openssl s_server -quiet -www -accept 127.0.0.1:18443 \
			-cert "$tmp/server.pem" -key "$tmp/server.key" > "$tmp/server.log" 2>&1 &
		server_pid=$!
		sleep 1

		echo "Unconfigured default CA store must reject the test certificate:"
		if qemu-arm -cpu arm926 -L /sdk \
			-E LD_LIBRARY_PATH=/atomic:/nasgcc:/sdk/lib:/sdk/usr/lib \
			/test/curl-tls-probe https://localhost:18443/; then
			echo "TLS unexpectedly accepted a certificate with the unconfigured default CA store" >&2
			exit 1
		fi
		echo "Explicit trusted test CA:"
		qemu-arm -cpu arm926 -L /sdk \
			-E LD_LIBRARY_PATH=/atomic:/nasgcc:/sdk/lib:/sdk/usr/lib \
			-E AMULE_CURL_CA_BUNDLE="$tmp/ca.pem" \
			/test/curl-tls-probe https://localhost:18443/
		echo "Explicit trusted test CA directory:"
		qemu-arm -cpu arm926 -L /sdk \
			-E LD_LIBRARY_PATH=/atomic:/nasgcc:/sdk/lib:/sdk/usr/lib \
			-E AMULE_CURL_CA_PATH="$tmp/ca-dir" \
			/test/curl-tls-probe https://localhost:18443/
		echo "Hostname mismatch must be rejected:"
		if qemu-arm -cpu arm926 -L /sdk \
			-E LD_LIBRARY_PATH=/atomic:/nasgcc:/sdk/lib:/sdk/usr/lib \
			-E AMULE_CURL_CA_BUNDLE="$tmp/ca.pem" \
			/test/curl-tls-probe https://127.0.0.1:18443/; then
			echo "TLS unexpectedly accepted a hostname mismatch" >&2
			exit 1
		fi
		echo "Explicit untrusted CA must be rejected:"
		if qemu-arm -cpu arm926 -L /sdk \
			-E LD_LIBRARY_PATH=/atomic:/nasgcc:/sdk/lib:/sdk/usr/lib \
			-E AMULE_CURL_CA_BUNDLE="$tmp/missing-ca.pem" \
			/test/curl-tls-probe https://localhost:18443/; then
			echo "TLS unexpectedly accepted a certificate without a trusted CA" >&2
			exit 1
		fi
		echo "Explicit untrusted CA directory must be rejected:"
		if qemu-arm -cpu arm926 -L /sdk \
			-E LD_LIBRARY_PATH=/atomic:/nasgcc:/sdk/lib:/sdk/usr/lib \
			-E AMULE_CURL_CA_PATH="$tmp/untrusted-dir" \
			/test/curl-tls-probe https://localhost:18443/; then
			echo "TLS unexpectedly accepted a certificate from an untrusted CA directory" >&2
			exit 1
		fi
		echo "TLS trust and rejection checks passed"
	'
