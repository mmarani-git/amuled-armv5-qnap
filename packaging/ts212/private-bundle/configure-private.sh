#!/bin/sh
set -eu

base=$(CDPATH= cd "$(dirname "$0")" && pwd)
config_dir=$base/config
data_dir=$base/data
run_dir=$base/run

if [ -e "$config_dir/amule.conf" ]; then
	printf '%s\n' "Refusing to overwrite existing $config_dir/amule.conf" >&2
	exit 1
fi

umask 077
mkdir -p "$config_dir" "$data_dir/Temp" "$data_dir/Incoming" "$run_dir" "$base/home"

cat > "$config_dir/amule.conf" <<EOF
[eMule]
Address=127.0.0.1
Port=4662
UDPPort=4672
UDPEnable=0
Autoconnect=0
ConnectToED2K=0
ConnectToKad=0
Serverlist=0
AddServerListFromServer=0
AddServerListFromClient=0
UPnPEnabled=0
TempDir=$data_dir/Temp
IncomingDir=$data_dir/Incoming

[ExternalConnect]
AcceptExternalConnections=0
ECAddress=127.0.0.1
ECPort=48072
UPnPECEnabled=0
EOF

IFS= read -r password || {
	printf '%s\n' "Read an EC password from stdin." >&2
	exit 1
}
if [ -z "$password" ]; then
	printf '%s\n' "The EC password must not be empty." >&2
	exit 1
fi
printf '%s\n' "$password" > "$run_dir/ec-password"
unset password

export HOME=$base/home
export LD_LIBRARY_PATH=$base/lib
export AMULE_CURL_CA_BUNDLE=$base/certs/ca-certificates.crt
"$base/bin/amuled" --config-dir="$config_dir" --set-ec-pass-stdin \
	< "$run_dir/ec-password"
printf '%s\n' "Private configuration created; EC password is stored in $run_dir/ec-password"
