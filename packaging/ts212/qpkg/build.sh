#!/bin/sh
set -eu

if [ "$#" -ne 4 ]; then
	echo "Usage: sh $0 QDK_DIR QNAP_SYSROOT PRIVATE_BUNDLE NEW_OUTPUT_DIR" >&2
	exit 2
fi

qdk=$(realpath "$1")
sysroot=$(realpath "$2")
bundle=$(realpath "$3")
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
[ -f "$qdk/bin/qbuild" ] && [ -f "$qdk/scripts/qinstall.sh" ] &&
	[ -x "$qdk/../../bin/qpkg_encrypt" ] &&
	[ -f "$sysroot/usr/include/stdio.h" ] && [ -f "$bundle/SHA256SUMS" ] || {
	echo "Missing QDK, QNAP sysroot, or verified private bundle" >&2
	exit 1
}
(cd "$bundle" && sha256sum -c SHA256SUMS)

mkdir -- "$4"
output=$(realpath "$4")
stage=$(mktemp -d "$output/.qdk-stage.XXXXXX")
cleanup() {
	rm -rf -- "$stage"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

mkdir -p "$stage/qdk" "$stage/project/shared/licenses" "$stage/project/icons" "$stage/project/arm-x19/bin" \
	"$stage/project/arm-x19/lib" "$stage/project/arm-x19/certs"
cp -a "$qdk/." "$stage/qdk/"
python3 "$source_dir/patch-qdk.py" "$stage/qdk"
cp "$source_dir/qpkg.cfg" "$source_dir/package_routines" "$stage/project/"
cp "$source_dir/amuled-ts212.sh" "$stage/project/shared/"
cp "$source_dir/setup-state.py" "$stage/project/shared/"
cp "$source_dir/storage.py" "$source_dir/migrate-storage.py" "$stage/project/shared/"
cp "$source_dir/check-ec.py" "$stage/project/shared/"
cp "$source_dir/../../../org.amule.aMule.png" "$stage/project/icons/aMuleTS212.png"
cp "$source_dir/../../../org.amule.aMule.png" "$stage/project/icons/aMuleTS212_80.png"
cp "$source_dir/../../../LICENSE.md" "$source_dir/../../../docs/THIRDPARTY.md" \
	"$stage/project/shared/licenses/"
cp "$source_dir/../../../src/webapi/static/js/vendor/htm.LICENSE" \
	"$stage/project/shared/licenses/Apache-2.0.txt"
chmod 755 "$stage/project/shared/amuled-ts212.sh"
cp "$bundle/bin/amuled" "$stage/project/arm-x19/bin/"
cp "$bundle/lib/libstdc++.so.6" "$bundle/lib/libatomic.so.1" "$stage/project/arm-x19/lib/"
cp "$bundle/certs/ca-certificates.crt" "$stage/project/arm-x19/certs/"

podman run --rm --network=none --userns=keep-id \
	-v "$sysroot:/sdk:ro" -v "$source_dir/run-as-amuled.c:/src.c:ro" \
	-v "$stage/project/arm-x19/bin:/build:rw" localhost/amuled-ts212-buildhost sh -ec '
		arm-linux-gnueabi-gcc --sysroot=/sdk -B/sdk/usr/lib/ -B/sdk/lib/ \
			-march=armv5te -mfloat-abi=soft -no-pie -nostdinc -fgnu89-inline \
			-isystem "$(arm-linux-gnueabi-gcc -print-file-name=include)" \
			-isystem /sdk/usr/include -Wall -Wextra -Werror -O2 \
			/src.c -o /build/run-as-amuled
	'

PATH="$qdk/../../bin:$PATH" QDK_PATH="$stage/qdk" "$stage/qdk/bin/qbuild" --root "$stage/project" \
	--build-arch arm-x19 --gzip --build-dir "$output"
echo "Experimental QPKG built in $output."
