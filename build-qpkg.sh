#!/usr/bin/env bash
set -euo pipefail

fail() { printf '%s\n' "$*" >&2; exit 1; }

root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
[[ -n ${TS212_DEPENDENCY_ROOT:-} ]] || fail "Set TS212_DEPENDENCY_ROOT to the prepared input directory."
deps=$(realpath -e -- "$TS212_DEPENDENCY_ROOT") || fail "Cannot resolve the prepared input directory."
[[ -d $deps ]] || fail "The prepared input path is not a directory."
inputs=$deps/local-build-inputs
for file in inputs.sha256 inputs.links buildhost-image-id buildhost.oci.tar; do
	[[ -f $inputs/$file ]] || fail "Missing prepared input: $inputs/$file"
done
for command in git podman ssh sha256sum realpath python3 nice ionice df awk; do
	command -v "$command" >/dev/null || fail "Missing required command: $command"
done
available_kb=$(df -Pk "$deps" | awk 'NR == 2 {print $4}')
[[ $available_kb =~ ^[0-9]+$ && $available_kb -ge 524288 ]] ||
	fail "At least 512 MiB of free space is required in the prepared input filesystem."
version=$(sed -n 's/^QPKG_VER="\([0-9][0-9.]*\)"$/\1/p' "$root/packaging/ts212/qpkg/qpkg.cfg")
[[ $version =~ ^[0-9]+(\.[0-9]+)*$ ]] || fail "Cannot determine a numeric QPKG version."
timeouts=$(sed -n 's/^QPKG_TIMEOUT="\([0-9][0-9]*\),\([0-9][0-9]*\)"$/\1 \2/p' \
	"$root/packaging/ts212/qpkg/qpkg.cfg")
[[ $timeouts =~ ^[0-9]+\ [0-9]+$ ]] || fail "Cannot determine QPKG timeouts."
read -r start_timeout stop_timeout <<< "$timeouts"
service_timeout=$(sed -n 's/^stop_timeout=\([0-9][0-9]*\)$/\1/p' \
	"$root/packaging/ts212/qpkg/amuled-ts212.sh")
[[ $service_timeout =~ ^[0-9]+$ && $stop_timeout -gt $service_timeout ]] ||
	fail "QPKG stop timeout must exceed the service stop budget."

if [[ -z ${NAS_USERNAME:-} ]]; then
	read -r -p "NAS username: " NAS_USERNAME </dev/tty
fi
if [[ -z ${NAS_IP:-} ]]; then
	read -r -p "NAS address: " NAS_IP </dev/tty
fi
if [[ -z ${NAS_PASSWORD:-} ]]; then
	read -r -s -p "NAS password: " NAS_PASSWORD </dev/tty
	printf '\n' >&2
fi
[[ $NAS_USERNAME =~ ^[A-Za-z0-9._-]+$ && $NAS_IP =~ ^[A-Za-z0-9.:-]+$ ]] ||
	fail "Invalid NAS username or address."
[[ -n $NAS_PASSWORD && $NAS_PASSWORD != *$'\n'* ]] || fail "Invalid NAS password."

echo "Checking prepared input checksums..."
(cd "$deps" && sha256sum --quiet -c "$inputs/inputs.sha256") ||
	fail "Prepared input checksum verification failed."
while IFS=$'\t' read -r link target; do
	[[ -L $deps/$link && $(readlink -- "$deps/$link") == "$target" ]] ||
		fail "Prepared input symlink changed: $link"
done < "$inputs/inputs.links"

image=localhost/amuled-ts212-buildhost
if ! podman image exists "$image"; then
	podman load -i "$inputs/buildhost.oci.tar"
fi
expected_image=$(cat "$inputs/buildhost-image-id")
actual_image=$(podman image inspect "$image" --format '{{.Id}}')
[[ $actual_image == "$expected_image" ]] || fail "Build-host image does not match the prepared inputs."

umask 077
scratch=$(mktemp -d "${TMPDIR:-/tmp}/amuled-qpkg-ssh.XXXXXXXX")
cleanup() {
	rm -f -- "$scratch/askpass" "$scratch/libgcc_s.so.1"
	rmdir -- "$scratch"
}
trap cleanup EXIT
printf '%s\n' '#!/bin/sh' 'printf "%s\n" "$NAS_PASSWORD"' > "$scratch/askpass"
chmod 700 "$scratch/askpass"
echo "Checking NAS ABI library..."
export NAS_PASSWORD
SSH_ASKPASS="$scratch/askpass" SSH_ASKPASS_REQUIRE=force DISPLAY=:0 \
	ssh -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -o NumberOfPasswordPrompts=1 \
	-o PreferredAuthentications=password,keyboard-interactive -- "$NAS_USERNAME@$NAS_IP" \
	'cat /lib/libgcc_s.so.1' </dev/null > "$scratch/libgcc_s.so.1" ||
	fail "Could not read the target ABI library over SSH."
unset NAS_PASSWORD
cmp -s "$scratch/libgcc_s.so.1" "$deps/nas-abi/libgcc_s.so.1" ||
	fail "NAS ABI library differs from the prepared input; refusing to build."

umask 022
commit=$(git -C "$root" rev-parse --short=12 HEAD)
state=clean
[[ -z $(git -C "$root" status --porcelain) ]] || state=dirty
output=$(mktemp -d "$deps/local-qpkg-${commit}-XXXXXXXX")
printf 'Build output: %s\n' "$output"

sh "$root/packaging/ts212/build-amuled.sh" "$deps" "$output/daemon-build"

bundle=$output/private-bundle
mkdir -p "$bundle/bin" "$bundle/lib" "$bundle/certs"
cp "$output/daemon-build/src/amuled" "$bundle/bin/amuled"
cp -L "$deps/libstdcxx-threaded-v3/stage/usr/lib/libstdc++.so.6" "$bundle/lib/"
cp -L "$deps/libatomic-arm-build-v2/.libs/libatomic.so.1" "$bundle/lib/"
cp "$deps/private-bundle-0.4.1/certs/ca-certificates.crt" "$bundle/certs/"
(cd "$bundle" && sha256sum bin/amuled lib/libstdc++.so.6 lib/libatomic.so.1 certs/ca-certificates.crt > SHA256SUMS)

sh "$root/packaging/ts212/qpkg/build.sh" \
	"$deps/qdk-2.5.3-host/extracted/usr/share/QDK" \
	"$deps/qnap-sdk-extract/opt/cross-project/arm/marvell/arm-none-linux-gnueabi/libc" \
	"$bundle" "$output/qpkg"
shopt -s nullglob
packages=("$output"/qpkg/*.qpkg)
[[ ${#packages[@]} -eq 1 ]] || fail "Expected exactly one QPKG in $output/qpkg."
package=$output/qpkg/aMuleTS212_${version}_local_${commit}_${state}_arm-x19.qpkg
mv -- "${packages[0]}" "$package"
{
	printf 'Source commit: '
	git -C "$root" rev-parse HEAD
	printf 'Source state: %s\n' "$state"
	printf 'Source status:\n'
	git -C "$root" status --short
	printf 'Tracked source diff SHA-256: '
	git -C "$root" diff --binary HEAD | sha256sum
	printf 'Build-host image: %s\n' "$actual_image"
	printf 'Prepared input manifest SHA-256: '
	sha256sum "$inputs/inputs.sha256"
	printf 'Package metadata version: %s (local build, not a release)\n' "$version"
	printf 'Storage pointer: /mnt/HDA_ROOT/.config/aMuleTS212/storage-root\n'
	printf 'Missing-pointer default: /mnt/HDA_ROOT/.config/aMuleTS212-runtime (unless retained markers conflict)\n'
	printf 'Shutdown allowance: service %ss; QPKG start/stop %ss/%ss\n' \
		"$service_timeout" "$start_timeout" "$stop_timeout"
	printf 'Package SHA-256: '
	sha256sum "$package"
} > "$output/build-manifest.txt"
printf 'Local QPKG: %s\n' "$package"
