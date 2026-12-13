# TS-212 build-host experiment

## Local QPKG build

`build-qpkg.sh` in the repository root builds the daemon and QPKG from the
prepared dependency tree and checks the NAS's `libgcc_s.so.1` against that
tree. It does not install or restart anything on the NAS. This requires Linux,
Podman, OpenSSH, Python 3, Git, `sha256sum`, `nice`, `ionice` and the existing
prepared inputs. The tested directory is `~/amuled-ts212-build`; it is not a
verified recipe for recreating the dependencies from source. The build checks
for at least 512 MiB of free space on the input filesystem; larger builds may
need more.

```sh
export TS212_DEPENDENCY_ROOT="$HOME/amuled-ts212-build"
export NAS_USERNAME=admin
export NAS_IP=192.0.2.1  # Replace with the NAS address.
./build-qpkg.sh
```

Set `NAS_PASSWORD` in the environment or enter it at the hidden prompt. Missing
username and address are also prompted for. SSH requires an already trusted
host key; it does not automatically accept an unknown or changed key. An
environment password may be visible to privileged or same-user processes on
a shared host. Do not commit credentials, NAS configuration, or this input
tree. The script's password helper is private and removed on exit.

The prepared tree must contain the directories listed below, the extracted
QDK 2.5.3 at `qdk-2.5.3-host/extracted/usr/share/QDK`, and the CA bundle at
`private-bundle-0.4.1/certs/ca-certificates.crt`. Its `local-build-inputs/`
contains `inputs.sha256` and `inputs.links` for the prepared files and
symlinks, `buildhost-image-id`, `installed-packages.txt`, and the archived
`buildhost.oci.tar` image. Preserve these files together; a missing image is
loaded from the archive and its ID is checked before use. The checksums record
the prepared state; they do not prove the provenance or licensing of inputs.
Changing inputs or the image requires a deliberate, verified replacement of
the inventory, not merely editing the checksums to hide a mismatch. See
[Preserving and restoring the prepared inputs](#preserving-and-restoring-the-prepared-inputs)
before relying on this directory for future builds.

Each invocation creates a new `local-qpkg-*` directory under the input root,
with the daemon build, fresh private bundle, QPKG, and build manifest. The
package retains `0.4.1` metadata but its filename and manifest identify it as a
local build and record the source commit and worktree state. It is not the
published 0.4.1 release. A dirty source tree is identified but is not captured
in full; preserve the source changes separately. The image and prepared
dependencies make repeat builds possible without rebuilding them, but neither
a clean-room nor a bit-for-bit reproducible build is established.

## Preserving and restoring the prepared inputs

The prepared dependencies are not in Git, and `build-qpkg.sh` does not create
them. To recover the same inputs if the directory is lost, first make a backup
on a separate filesystem or machine. The following Bash commands archive only
the required input paths, including the image and inventories; they do not
include previous daemon builds or QPKG outputs. Stop any builds or other changes
to the input tree first. The backup can contain NAS-derived files and other
sensitive data: keep it private and do not publish it without reviewing
provenance and licenses.

Set `TS212_DEPENDENCY_ROOT` to the existing tree and `TS212_BACKUP_DIR` to a
**new**, private directory outside that tree. Its parent must already exist.
These commands require GNU `tar`, `realpath`, `sha256sum`, `nice` and `ionice`:

```bash
set -euo pipefail
root=$(realpath -e -- "${TS212_DEPENDENCY_ROOT:?Set TS212_DEPENDENCY_ROOT}")
backup=$(realpath -m -- "${TS212_BACKUP_DIR:?Set TS212_BACKUP_DIR}")
case "$backup/" in "$root/"*) echo "Backup must be outside the input tree" >&2; exit 1 ;; esac

# Check the prepared snapshot before archiving it.
(
  cd "$root"
  sha256sum --quiet -c local-build-inputs/inputs.sha256
  while IFS=$'\t' read -r link expected; do
    [[ -L $link && $(readlink -- "$link") == "$expected" ]] || {
      echo "Input symlink changed: $link" >&2; exit 1;
    }
  done < local-build-inputs/inputs.links
)

umask 077
mkdir -m 700 -- "$backup"  # Refuses to overwrite an existing backup.
paths=(
  qnap-sdk-extract/opt/cross-project/arm/marvell/arm-none-linux-gnueabi/libc
  libstdcxx-threaded-v3/stage/usr libatomic-arm-build-v2/.libs
  wx-arm-build-v4/stage/target cryptopp-target
  zlib-arm-build zlib-source/zlib-1.4 curl-arm-build-v2 curl-source/curl-8.23.0
  openssl-arm-build-v2/stage/target pcre2-arm-build boost-target-headers
  maxminddb-arm-build/stage/target/maxminddb nas-abi/libgcc_s.so.1
  qdk-2.5.3-host/extracted/usr/share/QDK qdk-2.5.3-host/extracted/usr/bin/qpkg_encrypt
  private-bundle-0.4.1/certs/ca-certificates.crt local-build-inputs
)
nice -n 19 ionice -c 3 tar -C "$root" -cf "$backup/ts212-inputs.tar" -- "${paths[@]}"
(cd "$backup" && sha256sum ts212-inputs.tar > ts212-inputs.tar.sha256 &&
  sha256sum -c ts212-inputs.tar.sha256)
```

The archive is uncompressed and needs sufficient free space. Retain the archive
and checksum together, and keep a trusted checksum separately if integrity
against tampering matters. This is a backup of prepared binaries, not their
complete corresponding sources.

To restore, set `TS212_BACKUP_DIR` to that backup and
`TS212_DEPENDENCY_ROOT` to a **new, nonexistent** directory whose parent
already exists. Extract only a trusted archive; the commands refuse to overwrite
an existing tree, preserve symlinks and executable permissions, and verify the
restored inventory:

```bash
set -euo pipefail
backup=$(realpath -e -- "${TS212_BACKUP_DIR:?Set TS212_BACKUP_DIR}")
root=$(realpath -m -- "${TS212_DEPENDENCY_ROOT:?Set TS212_DEPENDENCY_ROOT}")
[[ ! -e $root && ! -L $root ]] || { echo "Input directory already exists" >&2; exit 1; }
(cd "$backup" && sha256sum -c ts212-inputs.tar.sha256)
umask 077
mkdir -m 700 -- "$root"
nice -n 19 ionice -c 3 tar --extract --file="$backup/ts212-inputs.tar" \
  --directory="$root" --no-same-owner --same-permissions
(
  cd "$root"
  sha256sum --quiet -c local-build-inputs/inputs.sha256
  while IFS=$'\t' read -r link expected; do
    [[ -L $link && $(readlink -- "$link") == "$expected" ]] || {
      echo "Input symlink changed: $link" >&2; exit 1;
    }
  done < local-build-inputs/inputs.links
)
```

Then run `build-qpkg.sh` with the restored root and NAS credentials. If the
build-host image is absent, the script loads the archived image. If the image
tag already exists with a different ID, it stops instead of replacing that tag.
A restored input snapshot still needs the target NAS and normal artifact checks;
archive checksums alone do not prove compatibility or trustworthiness.

### If no input backup exists

There is **no verified complete from-scratch recipe** for this tree. The
[dependency guide](DEPENDENCIES.md) records available source hashes, build
order, target flags and partial scripts, but the libstdc++, libatomic,
wxWidgets and other preparation/staging steps are not all captured or
validated. The NAS supplies its `libgcc_s.so.1`, not the complete
cross-compiler and dependency stack. Rebuilding the container can also
produce a different image because its package versions are not fully pinned.
Recover a trusted prepared tree and image from another backup if possible;
otherwise the missing steps must be reconstructed and the resulting inputs
independently validated before creating a new inventory and building a QPKG.
Do not treat locally regenerated checksums as proof that rebuilt inputs are
compatible or safe.

## Building the ARM daemon with prepared dependencies

`build-amuled.sh DEPENDENCY_ROOT BUILD_DIRECTORY` configures and builds the
GeoIP-enabled ARM daemon in an isolated Podman container. The output directory
must be new or empty, or previously initialized by this script with the same
source and dependency paths. Re-run it for incremental builds; use a fresh
directory after changing the dependency stack or build-host image. The script
does not create that stack. It expects these paths relative to `DEPENDENCY_ROOT`:

For source pins, build stages and Linux/Windows host guidance, see
[DEPENDENCIES.md](DEPENDENCIES.md).

- `qnap-sdk-extract/opt/cross-project/arm/marvell/arm-none-linux-gnueabi/libc`
- `libstdcxx-threaded-v3/stage/usr`, `libatomic-arm-build-v2/.libs`, `nas-abi`
  (including the NAS-compatible `libgcc_s.so.1`)
- `wx-arm-build-v4/stage/target`, `cryptopp-target`
- `zlib-arm-build`, `zlib-source/zlib-1.4`
- `curl-arm-build-v2`, `curl-source/curl-8.23.0`
- `openssl-arm-build-v2/stage/target`, `pcre2-arm-build`, `boost-target-headers`
- `maxminddb-arm-build/stage/target/maxminddb`

These are prebuilt ARMv5TE-compatible dependencies and target headers, not
the host distribution's default libraries. The sysroot and library setup,
including the special C++ runtime, cannot be replaced with a stock ARM
compiler's default sysroot. The experiments below describe their provenance
and known limitations; some dependency preparation remains manual and is not
a verified clean-room build. Preserve the prepared tree if repeat builds are
needed. See the [root README](../../README.md#qnap-ts-212-armv5-cross-build)
for the commands, output, and deployment caveats.

The following commands prepare a **build host**, not an installable NAS
package. They do not install or run anything on the NAS. Run them from the
repository root, and keep the build output outside the checkout:

```sh
podman build -t amuled-ts212-buildhost -f packaging/ts212/Containerfile .
mkdir "$HOME/amuled-ts212-build/native-example"
podman run --rm --network=none --userns=keep-id \
  -v "$PWD:/src:ro" -v "$HOME/amuled-ts212-build/native-example:/build:rw" \
  amuled-ts212-buildhost sh -ec '
    cmake -S /src -B /build -G Ninja \
      -DBUILD_MONOLITHIC=OFF -DBUILD_DAEMON=ON -DBUILD_ED2K=OFF \
      -DBUILD_AMULECMD=OFF -DBUILD_REMOTEGUI=OFF -DBUILD_AMULEAPI=OFF \
      -DBUILD_TESTING=OFF -DENABLE_NLS=OFF -DENABLE_IP2COUNTRY=OFF \
      -DENABLE_UPNP=OFF -DENABLE_BFD=OFF -DENABLE_MEDIA_PROBE=OFF \
      -DENABLE_VERSION_CHECK=OFF
    cmake --build /build --target amuled --parallel 2
  '
```

The resulting binary is x86-64 and **must not be deployed to the NAS**. The
base image is pinned, but Debian package repositories can change; record the
image ID and `/installed-packages.txt` for each build. This is not yet a fully
reproducible dependency lock.

Debian Bookworm's stock wxWidgets disables `wxWebRequest` and fails the
project's configure check; the build host uses Trixie instead. This says
nothing about whether the NAS-compatible target dependencies can be built.

On 2026-11-22, a native daemon-only build at commit
`f8b9e90b782110fcdfc7310c3ff317e5481ec0c0` succeeded using build-host image
`d693c5bcb7744e1987c3232432bf9efde087040d44b97ed6fefc54205f3907ae`
(GCC 14.2, wxWidgets 3.2.8, Boost 1.83, Crypto++ 8.9). Its `--version`
prints the correct version but returns status 255; `--help` behaves likewise.
The source explicitly returns false from initialization after printing these
options; do not mistake that status for a link failure. The built executable
was verified as x86-64, not ARM.

The Debian `arm-linux-gnueabi` compiler is included for host-side experiments
only. Its default sysroot targets a newer libc and must not be used to produce
a NAS binary. A target toolchain/sysroot must first be verified against the
actual NAS's ARMv5TE EABI and glibc 2.5; check every ELF and dependency before
any deployment. Keep QNAP system libraries and services untouched.

## Observed target and next gates

On 2026-11-22, a read-only inspection of the user's TS-212 found an ARMv5TE
Feroceon 88F6281 and Linux 3.4.6. `/bin/busybox` is ELF32 little-endian ARM,
EABI5, with interpreter `/lib/ld-linux.so.3`; NAS libc 2.5 defines GLIBC_2.4
and GLIBC_2.5. Neither inspected ELF advertises VFP argument passing, and the
CPU feature list does not advertise VFP; verify the toolchain's floating-point
calling convention and generated instructions before running anything.

QNAP's development guide links its older [Marvell x19 toolchain](https://sourceforge.net/projects/qosgpl/files/QNAP%20NAS%20Tool%20Chains/cross-project-arm-20110901.tar.gz).
SourceForge lists its SHA-256 as
`ead28ea3a8daef4c597f18d12e7d5b764c9a80ca4c8791c6ce73f9232c54c399`;
check it before inspecting or using the archive.
The archive was checksum-verified; its compiler is GCC 4.2.1, too old for
C++17, while its ARM sysroot includes glibc 2.5. A compatible libc alone does
not establish a compatible C++ runtime or `libatomic`. Build and inspect a
tiny target probe before attempting the
full dependency stack. Never mix WSL/x86-64 headers or libraries into the
target sysroot.

QNAP's accompanying [ARM SDK guide](https://sourceforge.net/projects/qosgpl/files/QNAP%20NAS%20Tool%20Chains/Cross%20Toolchain%20SDK%20%28arm%29.pdf/)
describes an earlier archive and names an `arm-glibc-2.5.env` environment,
consistent with the NAS libc. This is encouraging but does not verify the
2011 archive's compatibility with the actual NAS. The guide's instructions to
extract as root to `/` or modify NAS boot configuration are **not** suitable
for this experiment and must not be followed.

A simple C test built with Debian GCC 12.2, `-march=armv5te` and
`-mfloat-abi=soft`, confirmed this distinction: it has EABI5 and the expected
interpreter but requires GLIBC_2.34. It is incompatible with the NAS's
glibc 2.5 and was not deployed.

Using the modern cross compiler with the QNAP sysroot, a tiny ARMv5TE
soft-float C probe was built, checked for `/lib/ld-linux.so.3` and GLIBC_2.4,
and run successfully on the NAS on 2026-11-22. Its checksum was verified on
the NAS before execution; the new private test directory was then removed.
The NAS admin endpoint returned HTTP 200 afterwards. This only tests C and the
system libc, not C++, `libatomic`, the daemon or long-term stability.

To repeat the host-side C probe build with the already-extracted SDK, use a
**new** output directory:

```sh
sh packaging/ts212/build-c-probe.sh \
  "$HOME/amuled-ts212-build/qnap-sdk-extract/opt/cross-project/arm/marvell/arm-none-linux-gnueabi/libc" \
  "$HOME/amuled-ts212-build/probe-new"
```

The Debian cross-compiler's prebuilt `libstdc++.so.6` requires GLIBC versions
up to 2.38 and cannot be shipped for this NAS. A compatible C++ runtime must
be built or otherwise sourced and validated; merely adding `--sysroot` to the
compiler command is not enough. A C++17 `std::string` probe using Debian's
preconfigured C++ headers and the old sysroot fails at compilation because
`aligned_alloc`, `at_quick_exit`, and `quick_exit` are absent in glibc 2.5.
An experimental standalone libstdc++ rebuild uses Debian's GCC 14.2.0
source archive (SHA-256
`e162a5ef3f0077ecae598c6556908d2ab80841532df3398072a96a6df6e6aa29`).
It requires the GCC POSIX gthread header to be available during configuration.
The first threaded attempt failed compiling libbacktrace because glibc 2.5's
old `extern inline` definitions conflict with modern C inline semantics;
`-fgnu89-inline` for C resolved that build failure. The resulting library's
direct GLIBC requirement is only 2.4, but an isolated C++ probe failed at
load time on the NAS: a `STB_GNU_UNIQUE` symbol was not resolved, likely
because the old glibc loader predates support for it. A rebuild with
`-fno-gnu-unique` produced a library without GNU unique symbols and a second
isolated probe successfully exercised `std::thread`, a mutex and exception
handling on the NAS. Both probe directories were removed. The admin endpoint
returned HTTP 200 afterwards and free memory/swap were close to baseline.
This is not a full runtime test and does not approve any daemon for deployment.

The runtime experiment can be repeated in a fresh output directory with
`build-libstdcxx-experiment.sh`, using the QNAP sysroot and GCC 14.2.0 source.
It is tied to the GCC 14 package paths in the current build-host image. Audit
the emitted ELF and complete library closure; the build host's default
`libgcc_s.so.1` itself requires GLIBC_2.34, so the passing probe linked against
a read-only copy of the NAS `libgcc_s.so.1`, not Debian's newer one.

An initial target zlib 1.4 cross-build also succeeded in WSL; the source
archive SHA-256 is
`02dd159783677a749c04adbdd02b55b8a2bcc7e054f51b76b549199a916ad584`.
Its shared library reports ARMv5TE and a GLIBC_2.4 requirement. It has not
been runtime-tested and is not yet a complete daemon dependency stack. The
build can be repeated in a fresh directory using `build-zlib-experiment.sh`.

For further dependency experiments, wxWidgets 3.2.12 and OpenSSL 3.5.9
sources were downloaded and checksum-verified against their release metadata.
Crypto++'s 8.9.0 release has published vulnerabilities, so an experimental
build uses upstream master commit `5873a73a231c95771f5bbf3466a484952fb22780`
instead of silently adopting the release. As of 2026-11-22, this was upstream
master, 35 commits ahead of the 8.9.0 tag, but it has no newer release tag.
The source review found that aMule uses RSA credit signatures, DH, X25519,
AEAD, hashes and KDFs; it does not use Crypto++ ElGamal/ECIES/DLIES, and the
linked daemon has no ElGamal symbols. The upstream master includes later
PolynomialMod2 validation and other cryptographic fixes. This is a focused
dependency review, not a blanket security audit or production approval.

The first Crypto++ archive unexpectedly contained ARMv7 assembly. A fresh
build with `CRYPTOPP_DISABLE_ASM` produced 151 ARMv5TE object files; check
the actual objects and runtime behavior, not just the compiler command line.
An isolated NAS smoke test produced the expected MD4 digest for `abc`, after
which the test files were removed. This is not a security review or full test.

The Debian `libatomic` is ARMv7 even though it targets GLIBC_2.4. Rebuilding
GCC 14's libatomic with `libat_cv_have_ifunc=no` produced ARMv5TE output
without IFUNC symbols. An isolated NAS test using two threads and a 64-bit
atomic counter passed; its temporary files were removed. The admin endpoint
still returned HTTP 200. This is a smoke test, not a concurrency proof.

OpenSSL 3.5.9 was cross-built statically with `no-asm` and `no-async` (the
old libc's `getcontext` family is stubbed). An isolated NAS test verified a
SHA-256 test vector and random-number initialization with the private
libatomic, then cleaned up. The NAS admin endpoint remained responsive after
the smoke test.

libcurl 8.23.0 was cross-built statically with the target OpenSSL and zlib;
its source SHA-256 is
`8dadd7d2536a314f982ad05a651b713f426bf7d02cc2c76cffb9796f2218e6c5`.
The first configuration picked up x86 host libraries via pkg-config and was
rejected. The second disabled host pkg-config discovery and optional unrelated
libraries. The original build did not test HTTPS; follow-up target TLS tests
are recorded below.

The target curl configuration has no compiled CA bundle or CA directory
(`CURL_CA_BUNDLE` and `CURL_CA_PATH` are unset), while target OpenSSL's
`OPENSSLDIR` is `/target/ssl`, which is not present on the NAS. Therefore the
default TLS trust store is unusable. `HTTPDownload.cpp` now accepts
`AMULE_CURL_CA_BUNDLE` and `AMULE_CURL_CA_PATH` and passes them to libcurl;
configuration failures fail the request closed. `curl-tls-smoke.sh` passed
under QEMU: a trusted CA file and hashed CA directory were accepted, while
missing/untrusted stores and a hostname mismatch were rejected. A separate
QEMU libcurl request to the GitHub Releases API also succeeded with the
current host CA bundle. This tests the target curl/OpenSSL stack, not the
complete `wxWebRequest` application flow. A private trial must supply a
current CA bundle or select a suitable existing trust directory; do not rely
on the NAS's 2018 certificate directory without validating its roots.

The upstream release check on 2026-11-22 found curl 8.23.0 and PCRE2 10.49
to be their latest releases; the curl release includes its published security
fixes. OpenSSL 3.5.9 is a security-patched build in the 3.5 series. Recheck
these versions and advisories before any release; the base image's distro
packages remain only partially pinned.

wxWidgets 3.2.12 was configured headless with wxWebRequest enabled. Its
upstream `std::lround` calls do not compile with the target-configured
libstdc++, which disables the full C99 math group when glibc's long-double
functions are missing. `wx-glibc25-round.patch` tests a narrow fallback to
`lround`/`lroundf`, both present in the SDK libc. With this patch wx Base/Net
compiled in WSL. The first experiment used bundled PCRE2 10.37; the newer
ARM daemon instead links separately built PCRE2 10.49 without JIT (source
SHA-256 `929f0b20e62879252a15886b06c89f1edef61a363cbd5826fb041080a5e557ae`).
The wx compatibility patch still needs review before release.

`experimental-toolchain.cmake` is for the current Podman experiment and uses
container mount paths; it is not a standalone or production-ready SDK. A
target build must still audit sysroot leakage, CPU features, dynamic linker
closure and security before being considered for NAS deployment.

An experimental ARM `amuled` built from the pinned commit plus the local
portability changes. Its interpreter is `/lib/ld-linux.so.3`, its recorded
GLIBC requirements are 2.4, and its direct dynamic dependencies are libc,
libm, libdl, librt, libpthread, libgcc_s, and private libstdc++/libatomic.
It passed a checksum-verified loader and `--version` check on the NAS without
starting the daemon; the test files were removed. The NAS's admin endpoint
remained reachable. This does not demonstrate daemon startup, safe resource
usage, TLS verification, persistence or download correctness.

Under `qemu-arm -cpu arm926` in a `podman --network=none` container, the ARM
daemon started using disposable paths, auto-connect disabled, and authenticated
EC bound to loopback. It ran for 20 seconds and logged a clean shutdown after
SIGINT. `timeout` returned 124 because it initiated that signal. A preceding
test established that the daemon exits when EC is disabled. Neither test
measures native NAS resource usage or proves network/data correctness.
An additional isolated run used a native WSL `amulecmd`: an incorrect EC
password was explicitly rejected, the correct password connected and reported
both eD2k and Kad disconnected, and the emulated daemon shut down cleanly.
`ec-auth-smoke.py` checks the messages rather than the client's exit code,
because `amulecmd` returned status 0 even for the failed authentication.
The EC smoke test also passed with the newer PCRE2 10.49 daemon; only the
earlier PCRE2 10.37 binary had received the native NAS `--version` check at
that point.

On 2026-11-22, the current PCRE2 10.49 daemon and private libstdc++/libatomic
were staged in a new private NAS directory after recording load 3.78, MemFree
about 23 MB and SwapFree about 477 MB. All three files were SHA-256 verified
against the host artifacts before execution. The NAS loader resolved both
private runtimes from that directory; `amuled --version` printed the expected
revision and returned 255, as expected. The directory was removed afterwards.
Post-test, the admin endpoint returned HTTP 200, no `amuled` process or EC
listener remained, MemFree was about 38 MB and SwapFree about 474 MB. The
daemon was not started; this does not test its runtime resource use or normal
operation.

The user explicitly authorized a private, manual trial despite the NAS's
normal background load and accepted the pre-2038 limit for this experiment
only. This does not waive the resource checks, loopback-only listener
requirement, or rollback plan below.

The target glibc 2.5 headers define `time_t` as a 32-bit `long`; a cross-compile
probe confirmed `sizeof(time_t) == 4`, both normally and with `_TIME_BITS=64`.
This libc does not provide the time64 ABI. The NAS runs Linux 3.4.6, predating
the Linux 5.1 time64 syscalls. This cannot be fixed for the full daemon and its
libraries without replacing/upgrading the NAS OS runtime, which is outside
the allowed scope. Y2038 remains a production release blocker. The user
accepted a pre-2038 horizon solely for a manually controlled experimental
trial; this does not make the build production-ready.

## Private experimental bundle

`private-bundle/` contains manual configure/start/stop/verify scripts. The
configuration binds EC and P2P TCP to `127.0.0.1`, disables client UDP,
eD2k/Kad auto-connect and UPnP, and keeps config/data/logs under the bundle.
`configure-private.sh` reads the EC password from stdin and stores it in a
mode-600 file; do not pass it on a command line or print it. `start-private.sh`
does not daemonize or install an autostart service. `stop-private.sh` sends
SIGINT only to the PID recorded for this bundle.

Before any NAS execution, stage the files in a new directory under
`/share/MD0_DATA`, verify the transfer and `SHA256SUMS`, and run the native
loader/version check. Refresh memory/load, listener and admin-HTTP checks.
After startup, verify both TCP listeners are on loopback, client UDP is absent,
and the NAS admin endpoint remains responsive. Stop by the bundle's script if
any listener or resource check fails. Do not use `/mnt/ext`, firmware paths,
system libraries, autostart, or public control ports.

`ec-auth-smoke.py` runs in the network-isolated emulator and verifies
loopback-only P2P/EC TCP sockets, the absence of the client UDP socket,
explicit rejection of a wrong EC password, acceptance of the correct
password, inactive eD2k/Kad networks, and clean shutdown. This is not a
substitute for the native NAS checks.

A preliminary manual trial was run on a TS-212 and later removed. Initially
its EC listener was restricted to loopback; a private relay was used because
that NAS's SSH configuration prohibited TCP forwarding. The relay uses authenticated SSH
sessions and the NAS's Bash `/dev/tcp` facility. Where an administrator
explicitly permits this, it can be run from the checkout as:

```sh
python3 packaging/ts212/ec-ssh-relay.py --target admin@NAS_HOST
```

The relay listens on local loopback port 48073; press Ctrl-C to stop it. A
matching remote client authenticated through it during the trial. A later
test enabled both eD2k and Kad, with eD2k reporting LowID and Kad firewalled.

### Experimental App Center package

The 0.3.0 build enables GeoIP for upload country flags in the embedded web UI.
It statically links a private libmaxminddb; no QNAP system library is installed
or replaced. Country artwork is embedded from the same PNGs as the desktop GUI.
The MMDB dataset is not bundled. At runtime, `geoip.mmdb` is disk-backed mmap
(resident pages remain reclaimable), with a configurable 3600-second/500-IP LRU
result cache; see [IP2Country.md](../../docs/IP2Country.md).

Build the private dependency from the upstream 1.14.1 release archive, SHA-256
`ca5c87d41339f8bc4daabb53e8a9356b3c995f2d2419b85d7bff823b2ecc252d`:

```sh
sh packaging/ts212/build-maxminddb.sh /path/to/qnap/sysroot \
  /path/to/libmaxminddb-1.14.1 /path/to/new/maxminddb-build
```

Mount `maxminddb-build/stage/target/maxminddb` as `/maxminddb` in the daemon's
existing cross-build container and configure with:

```sh
-DENABLE_IP2COUNTRY=ON \
-DMAXMINDDB_INCLUDE_DIR=/maxminddb/include \
-DMAXMINDDB_LIB=/maxminddb/lib/libmaxminddb.a
```

Use one low-priority build job on a shared host. Audit the resulting daemon's
ELF attributes, dynamic dependency closure and GLIBC requirements; run the ARM
artifact under `qemu-arm -cpu arm926` with the QNAP sysroot and private runtimes.
Run native REST/cache integration checks and the embedded-UI Playwright test
before packaging. QEMU correctness is not a native-NAS latency/RSS measurement.
The QPKG now includes project/artwork notices and the Apache-2.0 license.

The installer still refuses in-place upgrades. Do not silently uninstall or
overwrite an existing installation. Preserve the completed QPKG and report its
absolute path if the existing installation or unavailable NAS access prevents
safe deployment.

The package supports fresh installation and reinstall after removal, but
refuses in-place upgrades. It reuses retained identity and credentials and
selects an unused service UID/GID on a fresh install. It binds EC to all IPv4
interfaces. Startup allows 600 one-second readiness retries; QPKG start metadata
allows 630 seconds to leave a margin for service setup. This accommodates slow
disk I/O, for example during a full SMART test. Graceful service stop waits up
to 300 seconds; QPKG stop metadata allows 330 seconds. The old `migrate-trial.py`
is disabled because it creates the obsolete runtime layout.

### lightMule storage

The internal package and service identity remain `aMuleTS212` and
`amuled-svc`. Binaries stay under `/mnt/HDA_ROOT/.qpkg/aMuleTS212` and
root-only control state stays under `/mnt/HDA_ROOT/.config/aMuleTS212`.
The protected persistent root selector is
`/mnt/HDA_ROOT/.config/aMuleTS212/storage-root`: one absolute path followed by
a newline. `config`, `home`, `logs`, package-owned `Temp` and `Incoming`, and
`backups` are derived from that root. For this NAS the selected value is
`/share/DatiCondivisi/lightMule`; a generic package does not contain that
NAS-specific pointer. If the pointer is absent and retained path/inode markers
do not select another root, setup uses
`/mnt/HDA_ROOT/.config/aMuleTS212-runtime`. A present but invalid, unavailable,
or marker-conflicting pointer fails closed. An absent pointer with retained
RAID markers also fails closed; after validating that the intended root and
markers match, explicitly adopt it with:

```sh
/usr/local/bin/python /mnt/HDA_ROOT/.qpkg/aMuleTS212/storage.py adopt \
  /share/DatiCondivisi/lightMule
```

Startup initializes a fresh fallback only when no root or retained data/inode
markers exist and no stored EC credential or other retained control files are
present. A matching retained fallback gets its pointer restored without editing
`amule.conf`. The exact legacy fallback shape (service-owned mode-0700 root
containing only `config/` and `home/`) is upgraded in place after validating
owners, ACLs and the configuration file; hashes, settings and credentials are
left unchanged. Any other unmarked fallback tree fails closed.

The top directory is root-owned, mode 0711; live directories are service-owned,
mode 0700; `backups` and its contents are root-owned and private. Uninstall
retains both control state and data. A retained configuration keeps existing
download paths such as `/share/Download/tmp` and `/share/Download/Incoming`.

Setup and startup validate the selected writable mounted filesystem, owners,
modes, ACLs and directory identities and reject unexpected child mounts and
symlinks. QNAP share aliases are accepted; the root need not be under a
particular share name or RAID device. NAS `getfacl` and Python 2.7 are required;
missing ACL validation fails closed. The selected share parent must remain
writable by the trusted NAS user. This retains the accepted risk that another
local user with write access could rename or replace the root after validation;
no broad share permission changes are made.

The only new share directory is `lightMule`; no other DatiCondivisi entry is
traversed, modified, renamed or removed. Migration reads only the known legacy
runtime/data directories, their package backup sets, the two identified failed
packages and protected control state. It never removes any source, and does
not change the share's ownership, permissions or ACLs. Backups can contain
credentials: do not publish them.

### One-time retained-state migration

Before starting, make and verify an independent off-NAS backup, stop the daemon
gracefully and confirm shutdown, and ensure the package is not running. Copy
`storage.py` and `migrate-storage.py` together to a root-only directory on the
NAS, such as a private subdirectory of the control state. Calculate SHA-256
for each original local archive on the local machine. On the NAS set `FINAL`
and `PRE` to those lowercase hashes, and run as root:

```sh
TOOLS=/mnt/HDA_ROOT/.config/aMuleTS212/migration-tools
ARCHIVES=/share/DatiCondivisi/lightMule/backups/nas-uninstall-20261213-0003
/usr/local/bin/python "$TOOLS/migrate-storage.py" --config-source legacy \
  --archive-dir "$ARCHIVES" --final-sha256 "$FINAL" --pre-stop-sha256 "$PRE" --prepare
```

Transfer the unchanged local `final-config.tar` and `pre-stop-config.tar` into
that prepared root-only directory with exclusive creation (`O_EXCL` and
`O_NOFOLLOW`), mode 0600; never overwrite an existing archive. Then run the
same command **without** `--prepare`. The helper checks both supplied hashes,
copies and verifies every regular file, and retains originals. It records
source provenance and the previous data pointer in private backups. It rejects
symlinks, hard-linked files, special files, nested mounts, unsafe source
ownership or write permissions, conflicting destinations and ambiguous path
settings. Backups have private normalized ownership and modes, not the
original metadata; restore service ownership when rolling back.
Before copying, it conservatively requires three times the inventoried source
and archive sizes plus 64 MiB free.
This one-time helper requires the inventoried `.amule-ts212-pre-030.Z9nMxB`,
both `.local-backup-7b9b46b86663-20261212T195334Z` and
`.local-backup-7b9b46b86663-20261212T195631Z`, and both named failed packages;
it stops if any is missing.
If both old configurations exist, explicit `--config-source legacy` or
`--config-source alternative` is required. An incomplete marker prevents the
new service from starting; rerun the same command with the same hashes to
resume. A failed transfer or a conflict must be investigated, not overwritten.
If preparation was interrupted before the protected target inode was recorded,
it also stops for inspection rather than adopting an unmanaged directory.

With the daemon stopped and all old sources still present, rerun the command
with `--verify-only` to compare every retained tree and both archive checksums.
The helper does not delete sources, including either failed package or any
historical backup. Before any separately approved space reclamation, verify
the new daemon, configuration, downloads, restart and backup inventory. Keep
the independent local backup and a matched old launcher/config for rollback;
RAID is not an independent backup.

The QDK customization extracts on the protected system partition, avoids
restoring archive-owner UIDs, and copies the compressed payload at its exact
length. Unmodified QDK `--extract` cannot extract the custom header's payload.
The package is unsigned and requires the NAS's Python 2 runtime. See the
[root README](../../README.md) for current operation and limitations.
