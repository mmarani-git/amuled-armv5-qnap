#!/bin/sh
set -eu

base=$(CDPATH= cd "$(dirname "$0")" && pwd)
cd "$base"

while IFS=' ' read -r expected path; do
	[ -n "$expected" ] || continue
	actual=$(openssl dgst -sha256 "$path" | awk '{print $NF}')
	if [ "$actual" != "$expected" ]; then
		printf 'Checksum mismatch: %s\n' "$path" >&2
		exit 1
	fi
done < SHA256SUMS
printf '%s\n' "Private bundle checksums verified."
