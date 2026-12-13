# LightMule
This is a porting of amule optimized for memory usage on very limited devices. I started it to have a version that can manage my 2TB, 13k files archive on my old QNAP TS-212 NAS (256MB RAM total, Marvell 1.6GHz,ARM V5 architecture). Memory footprint is around 90-110MB under these circumstances.

This repo was forked from [amule](https://github.com/amule-project/amule) at commit f8b9e90b782110fcdfc7310c3ff317e5481ec0c0 (after v3.2.0 but before v3.3.0).

LightMule can build a QPKG package. The installer supports a fresh installation or reinstall after removal; in-place upgrades are not supported.
It can be built for the ARMv5 architecture.

GitHub CI builds only the Linux x86-64 daemon. Releases provide a static
`amuled` tarball and a source archive; other platform packaging recipes remain
available for local builds but are NOT tested nor mantained. The static daemon
does not include media metadata extraction.

## Embedded REST API and web UI
`amuled` has an opt-in, lightweight HTTP layer built in (no separate process, off by
default). It exists because EC's full update (`EC_OP_GET_UPDATE`) builds state for every
shared file, which makes a small NAS swap heavily. The embedded API never iterates shared
files, so its cost does not grow with the library: the REST scaling test shows the same
latency and memory with 20 and 30,000 shared files. This is completely distinct from the
`amuleapi` module, which being based on EC suffers for this behavior. This is currently tracked
as [issue 2841](https://github.com/amule-org/amule/issues/2841) on the original amule-org/amule. 

- **REST API**: login (token), stats, downloads (list, add, pause, resume, cancel), active
  uploads and one active search with paged results. See [docs/REST_API.md](docs/REST_API.md).
- **Web UI**: a small plain-JavaScript interface (no framework, no build step, no
  server-side rendering, about 18 KB gzipped) compiled into the daemon and served on the same
  port. See [docs/WEB_UI.md](docs/WEB_UI.md).

Enable it in `amule.conf` under `[ExternalConnect]`, then restart the daemon:

```ini
RestApiEnabled=1
RestApiAddress=127.0.0.1
RestApiPort=4714
```

It needs an EC password, and log in with that password. There is no TLS: keep the default
loopback address and use an SSH tunnel or a TLS reverse proxy, or accept that the password and
token cross your LAN in clear text. EC and `amulegui` keep working unchanged.

## Build from source
Install the prerequisites in [the upstream build guide](docs/INSTALL.md), including CMake 3.18 or newer.
For a native daemon-only build, from the repository root:

```sh
cmake -S . -B build -DBUILD_MONOLITHIC=OFF -DBUILD_DAEMON=ON \
  -DBUILD_REMOTEGUI=OFF
cmake --build build --target amuled
```

This builds for the machine running the compiler, **not** necessarily for the NAS.

### QNAP TS-212 ARMv5 cross-build

The NAS daemon is cross-compiled in a Podman container, using a modern ARM
compiler, the QNAP glibc 2.5 sysroot and separately built ARM dependencies.
The toolchain selects ARMv5TE and soft-float; a modern compiler's default
sysroot produces an incompatible binary. The script below reproduces the
daemon build configuration, including GeoIP, but **does not build the
dependency stack**. It requires the prepared dependency tree described in
[the target build notes](packaging/ts212/README.md), Podman, `nice`, `ionice`,
and the build-host image. There is no verified one-command build from scratch.
The [dependency preparation guide](packaging/ts212/DEPENDENCIES.md) records
the inputs and build stages for Linux and Windows with WSL 2.

```sh
nice -n 19 ionice -c 3 podman build -t amuled-ts212-buildhost \
  -f packaging/ts212/Containerfile .
sh packaging/ts212/build-amuled.sh \
  "$HOME/amuled-ts212-build" "$HOME/amuled-ts212-build/daemon-build"
```

The first argument is the prepared dependency root, with the directory layout
listed in [the build notes](packaging/ts212/README.md); the second is a new or
empty output directory. Re-run the command to rebuild using the same inputs.
It uses one low-priority build job without network access and produces
`daemon-build/src/amuled`. To select another prebuilt image, set
`TS212_BUILD_IMAGE`. Replacing dependencies in place or changing the image
requires a fresh build directory. This builds only the executable, not the
private runtime libraries, CA bundle, QPKG, or deployment; audit the ELF and
dependency closure before installing it. The legacy NAS runtime has an
unresolved year-2038 limitation.

### Windows x64 remote GUI (NO MORE MANTAINED)

Install [MSYS2](https://www.msys2.org/) and open its **CLANG64** shell.
Update MSYS2 as directed by its installer, then install the GUI build tools:

```sh
pacman -S --needed mingw-w64-clang-x86_64-toolchain \
  mingw-w64-clang-x86_64-cmake mingw-w64-clang-x86_64-ninja \
  mingw-w64-clang-x86_64-boost mingw-w64-clang-x86_64-crypto++ \
  mingw-w64-clang-x86_64-wxwidgets3.3-msw mingw-w64-clang-x86_64-pkgconf \
  mingw-w64-clang-x86_64-gettext mingw-w64-clang-x86_64-libmaxminddb \
  mingw-w64-clang-x86_64-ca-certificates mingw-w64-clang-x86_64-python \
  mingw-w64-clang-x86_64-zlib
```

From the source root, configure and build the remote GUI:

```sh
cmake -S . -B build-windows-gui -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_MONOLITHIC=OFF -DBUILD_REMOTEGUI=ON -DBUILD_DAEMON=OFF \
  -DBUILD_AMULECMD=OFF -DBUILD_ED2K=OFF -DBUILD_AMULEAPI=OFF \
  -DBUILD_TESTING=OFF -DENABLE_UPNP=OFF -DENABLE_MEDIA_PROBE=OFF \
  -DENABLE_BFD=OFF
cmake --build build-windows-gui --target amulegui --parallel 2
cmake --install build-windows-gui --prefix "$PWD/amulegui-portable"
```

The install includes the executable, translations, runtime DLLs and CA
bundle. For the full Windows package, see [the packaging guide](packaging/windows/README.md);
its build script forcibly stops running aMule processes and replaces its
staging directory.

## QPKG

### Local build with `build-qpkg.sh`

From the repository root, with the prepared dependency directory and a reachable NAS:

```sh
export TS212_DEPENDENCY_ROOT="$HOME/amuled-ts212-build"
./build-qpkg.sh
```

The script validates the inputs and build-host image, prompts for missing
`NAS_USERNAME`, `NAS_IP` and `NAS_PASSWORD`, checks the NAS ABI library, then
cross-builds the daemon and assembles the QPKG using the scripts below.
It does not create the dependency stack or deploy the package. See
[the TS-212 build notes](packaging/ts212/README.md#local-qpkg-build)
for prerequisites, input backup and recovery, and output details.

### Packaging an existing build

Building the daemon and packaging it are separate steps. The QPKG build
script takes QDK 2.5.3, the QNAP sysroot, a prebuilt verified private bundle
and a new output directory; it also requires Podman and the build-host image
described in the target build notes. It does not build the daemon or its
dependency stack:

```sh
sh packaging/ts212/qpkg/build.sh \
  /path/to/extracted/usr/share/QDK /path/to/qnap/sysroot \
  /path/to/verified/private-bundle /path/to/new/output-directory
```

The QDK directory must come from the extracted QDK 2.5.3 package, with its
`usr/bin/qpkg_encrypt` alongside `usr/share/QDK`. The bundle must contain
`SHA256SUMS`, the ARM daemon, private libraries and CA bundle. The script
verifies that manifest before packaging. The output directory must not already
exist.

Install the QPKG manually through App Center. In-place upgrades are not
supported; back up your configuration and data before uninstalling and
reinstalling. The installer reuses the retained service account,
configuration, EC password verifier and data. Reinstallation was tested in
an isolated mock QTS environment, not yet on a NAS. If installation fails,
inspect the installation log and retained state before retrying; do not
delete data to clear the error.

The package registers an App Center service and boot link, but startup after
a reboot has not been verified. It stores
executables under `/mnt/HDA_ROOT/.qpkg/aMuleTS212`, control state under
`/mnt/HDA_ROOT/.config/aMuleTS212`, runtime configuration under
`/mnt/HDA_ROOT/.config/aMuleTS212-runtime`, and downloads on the data volume.
The package uses a private CA bundle that must be kept current.
Startup allows a 10-minute readiness wait, with a 10-minute-30-second App Center
timeout, to accommodate slow disk I/O such as a full SMART test.

### Cleaning up an old or failed installation

The "upgrades are not supported" error can also mean that a failed installation
left its binaries behind after losing its App Center registration. Do not
bypass that check or create a registration by hand.

First stop the daemon as described below, wait for shutdown completion and
process exit, and back up the settings, `known.met`, `known2_64.met`, protected
control state and previous binary. For example, run this **on your computer**
to create a private off-NAS backup (choose a new destination filename):

```sh
(
  umask 077
  set -eC
  ssh admin@NAS_HOST '
    set -eu
    base=/mnt/HDA_ROOT/.qpkg/aMuleTS212
    runtime=$(/usr/local/bin/python "$base/storage.py" root)
    tar -C /mnt/HDA_ROOT -cf - .config/aMuleTS212 .qpkg/aMuleTS212 \
      -C "$runtime" config
  ' > lightmule-before-reinstall.tar
  tar -tf lightmule-before-reinstall.tar >/dev/null
)
```

Proceed only if the backup succeeds. It contains credentials: keep it private
and never commit or publish it. Downloaded/shared files are not included.

If the package is still registered, remove it through **App Center** before
reinstalling. If App Center has no entry but the old package directory remains,
use its generated uninstaller **on the NAS**, as an administrator with root
privileges, after the backup and with no installation or service operation
in progress:

```sh
(
  set -eu
  [ -z "$(/sbin/getcfg aMuleTS212 Install_Path -d '' -f /etc/config/qpkg.conf)" ] || {
    echo "Package is registered; remove it through App Center instead." >&2
    exit 1
  }
  /bin/sh /mnt/HDA_ROOT/.qpkg/aMuleTS212/.uninstall.sh
)
```

The uninstaller removes the old binaries and service/boot links, but retains
the service account, protected control state and runtime data. Do **not**
delete `/mnt/HDA_ROOT/.config/aMuleTS212`, the runtime configuration directory,
or the selected storage root (for this NAS, `/share/DatiCondivisi/lightMule`).
If the uninstaller is missing or fails, inspect the leftovers rather than
deleting data or forcing removal. Then reinstall the QPKG through App Center.

### Starting the service over SSH

After a successful installation, connect with `ssh admin@NAS_HOST` and run:

```sh
(
  set -eu
  [ "$(/sbin/getcfg aMuleTS212 Install_Path -f /etc/config/qpkg.conf)" = /mnt/HDA_ROOT/.qpkg/aMuleTS212 ] || {
    echo "Package registration is missing or unexpected; reinstall through App Center." >&2
    exit 1
  }
  /sbin/setcfg aMuleTS212 Enable TRUE -f /etc/config/qpkg.conf
  /etc/init.d/amuled-ts212.sh start
)
```

This enables the package for subsequent boots as well as starting it now.
Keep the SSH session open until the command returns; it can wait about
10 minutes for readiness. Follow the log in a second session using the
commands below. Use the service controller, not the daemon binary directly:
it supplies the private libraries, service identity and configuration paths.

### Stopping the service and checking a long shutdown

On the TS-212, shutdown can take several minutes, especially with a large
shared-file library or heavy swapping. App Center may already show **stopped**
while `amuled` is still saving state and exiting; that label is not proof that
the process has exited.

To request a graceful shutdown over SSH, connect as an administrator with
root privileges and run the installed service controller, not `kill -9`:

```sh
ssh admin@NAS_HOST
/etc/init.d/amuled-ts212.sh stop
```

Keep that SSH session open until the command returns. This stops the daemon
without changing App Center's enabled/start-at-boot setting. The controller
waits up to 300 seconds; a timeout does not mean the daemon has finished or
that its shutdown was cancelled.

In a second SSH session, follow the log from the configured storage root:

```sh
runtime=$(/usr/local/bin/python /mnt/HDA_ROOT/.qpkg/aMuleTS212/storage.py root) &&
  tail -f "$runtime/logs/amuled.log"
```

Look for **new timestamps for this shutdown**: `Now, exiting main app...`,
`aMule OnExit: Terminating core.`, and eventually `aMule shutdown completed.`
There may be long gaps between messages. Press Ctrl-C to stop following the
log (this does not stop the daemon). Check whether the process still exists:

```sh
ps | grep '[b]in/amuled'
```

A `D` state in `ps` or `top` means it is waiting on disk/page I/O, not
necessarily hung. Wait for the completion message **and** process exit before
restarting or replacing the binary; back up `known.met`, `known2_64.met` and
settings before doing so. Do not force-kill it while it may be saving metadata.
If a timed-out App Center stop leaves a `Service control is locked` error,
verify that both the daemon and any stop controller have exited before
attempting lock cleanup.

## EC and amulegui
EC and amulegui are still part of the project, although this fork was created exactly to get rid of them, due to the
inefficiency of certain EC operations. But the gui is not tested nor exercised: 
it is still part of the project only to avoid issues when porting changes from the original 
project to this one.

EC (External Connections) is aMule's remote-control protocol. Use an
`amulegui` built from a compatible revision; the 3.2.0 release does not support
the mandatory authentication and encryption used by this daemon. The package
listens on all NAS IPv4 interfaces, port 48072.
This is not a LAN-only firewall: exposing TCP 48072 to the internet also
exposes the control service. Prefer a VPN or SSH tunnel, use a strong unique
password, and restrict access with a firewall. If direct internet access is
necessary, forward TCP 48072 on the router to the NAS's stable LAN address;
this has not been tested. Do not enable EC UPnP.

For a slow daemon, the remote GUI's `remote.conf` in its configuration
directory can set these client-only timeouts in whole seconds:

```ini
[EC]
ConnectTimeoutSeconds=120
ReplyTimeoutSeconds=120
```

The connection timeout applies to initial connections and reconnects. The
reply timeout applies when requests are pending. Unset values default to 15
and 30 seconds, respectively. Values must be positive integers no greater
than 2147483; invalid values are reported in `remotelogfile` and use the
default. Restart the GUI after editing. `remote.conf` contains a password
credential; keep it private.

An administrator can retrieve the initially generated password over SSH,
provided it has not since been changed or removed:

```sh
ssh admin@NAS_HOST 'cat /mnt/HDA_ROOT/.config/aMuleTS212/ec-password'
```

To change it, connect to the NAS as an administrator with root privileges,
stop the service, then run the password command with a terminal. Enter the
new password twice; it is not echoed. Start the service afterwards:

```sh
/etc/init.d/amuled-ts212.sh stop &&
HOME=/mnt/HDA_ROOT/.config/aMuleTS212-runtime/home \
LD_LIBRARY_PATH=/mnt/HDA_ROOT/.qpkg/aMuleTS212/lib \
AMULE_CURL_CA_BUNDLE=/mnt/HDA_ROOT/.qpkg/aMuleTS212/certs/ca-certificates.crt \
  /mnt/HDA_ROOT/.qpkg/aMuleTS212/bin/run-as-amuled \
  /mnt/HDA_ROOT/.qpkg/aMuleTS212/bin/amuled \
  --config-dir=/mnt/HDA_ROOT/.config/aMuleTS212-runtime/config \
  --set-ec-pass-stdin &&
/etc/init.d/amuled-ts212.sh start
```

If the password command fails, the service stays stopped; resolve the error
before starting it again. The configuration stores a verifier rather than
the plaintext password. The protected `ec-password` file is **not updated**
when the password changes: it remains the old initial password and must not
be used to recover the new one. Protect or remove that stale file after a
successful change.