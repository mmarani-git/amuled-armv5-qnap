# TS-212 cross-build dependency guide

This guide records how the experimental ARMv5 daemon's dependency tree was
prepared, and how to use it on Linux or Windows. It is **not a verified
from-scratch build recipe**: several dependency build commands and the exact
build-host package versions were not captured in a single script. Preserve a
copy of the prepared tree if the build must be repeated. The daemon build
wrapper does not download or build these dependencies.

## Host environments

The tested host was x86-64 Linux under WSL 2, using rootless Podman and the
repository's Debian build-host image. Ubuntu can use the same container; the
host needs Podman, `nice`, `ionice`, and enough disk space for sources, build
trees and output. Build the image from the repository root:

```sh
nice -n 19 ionice -c 3 podman build -t amuled-ts212-buildhost \
  -f packaging/ts212/Containerfile .
```

The image includes CMake, Ninja, GCC 14 ARM cross-compilers and host tools.
Its base image is pinned, but its Debian package versions are not fully
locked. Record the image ID and `/installed-packages.txt`; rebuilding the
image later can produce a different toolchain. The build uses one job; do
the same when preparing dependencies on a shared machine.

On Windows, install an Ubuntu **WSL 2** distribution and run the Linux
commands inside that distribution, with Podman configured there. Prefer the
WSL Linux filesystem for the checkout and build trees. Visual Studio Build
Tools 2022 and MSVC target Windows by themselves; they do not supply the
QNAP Linux sysroot or the ARMv5 GNU toolchain used here. The full Visual
Studio 2022 IDE optionally supports [WSL CMake development](https://learn.microsoft.com/en-us/cpp/build/walkthrough-build-debug-wsl2?view=msvc-170),
but its default WSL configuration is not this containerized cross-build.
Use the WSL terminal and the repository wrapper unless a separate IDE
configuration supplies the same container, mounts and toolchain. Windows
Build Tools alone need neither a Visual Studio project nor an MSVC build.
The Ubuntu host and Windows IDE workflows have not been independently
validated end-to-end.

## Target and source inputs

The TS-212 target is little-endian ARMv5TE, EABI, soft-float, with glibc
2.5. The host compiler is `arm-linux-gnueabi-gcc` / `g++`, configured with
`--sysroot=/sdk -march=armv5te -mfloat-abi=soft`. Use the QNAP target headers
and libraries, not Debian's newer ARM sysroot. C code uses
`-fgnu89-inline`; C++ code uses `-fno-gnu-unique` and the target-configured
libstdc++ headers. See [experimental-toolchain.cmake](experimental-toolchain.cmake)
for the complete daemon flags and container paths.

The following archives were used in the existing build. Verify checksums
before extraction; these hashes identify the tested inputs, not an assurance
that these versions remain secure.

| Input | SHA-256 |
| --- | --- |
| [QNAP Marvell x19 toolchain, 20110901](https://sourceforge.net/projects/qosgpl/files/QNAP%20NAS%20Tool%20Chains/cross-project-arm-20110901.tar.gz) | `ead28ea3a8daef4c597f18d12e7d5b764c9a80ca4c8791c6ce73f9232c54c399` |
| Debian GCC 14.2.0 original source archive | `e162a5ef3f0077ecae598c6556908d2ab80841532df3398072a96a6df6e6aa29` |
| zlib 1.4 | `02dd159783677a749c04adbdd02b55b8a2bcc7e054f51b76b549199a916ad584` |
| OpenSSL 3.5.9 | `603f5602e2eef00d77fbd429d34dcd5822bb301757a1bc9cdb24c670f1eb859a` |
| curl 8.23.0 | `8dadd7d2536a314f982ad05a651b713f426bf7d02cc2c76cffb9796f2218e6c5` |
| wxWidgets 3.2.12 | `a62719bb5e1dcc41c1a6fc1eecd499c7ee8521f70402c7b1bb3342a1e16344e0` |
| PCRE2 10.49 | `929f0b20e62879252a15886b06c89f1edef61a363cbd5826fb041080a5e557ae` |
| libmaxminddb 1.14.1 | `ca5c87d41339f8bc4daabb53e8a9356b3c995f2d2419b85d7bff823b2ecc252d` |

The build also used Boost 1.83 headers and Crypto++ commit
`5873a73a231c95771f5bbf3466a484952fb22780` rather than the 8.9.0 release.
The Crypto++ review described in the [build notes](README.md) was limited;
review current advisories before reuse.

## Dependency preparation order

Use an isolated, new directory as `DEPENDENCY_ROOT`; do not overwrite an
existing tree. The paths in this section are relative to that root and
match [build-amuled.sh](build-amuled.sh). The following records the
configuration and order; it does not fill the missing clean-build commands.

1. Extract the QNAP archive into `qnap-sdk-extract`. Use only the sysroot
   `opt/cross-project/arm/marvell/arm-none-linux-gnueabi/libc` as `/sdk`;
   its GCC 4.2 is too old for this project. The build also used a read-only
   copy of the NAS's `libgcc_s.so.1` at `nas-abi/libgcc_s.so.1`, rather than
   Debian's incompatible newer runtime. Obtain and validate a suitable copy
   for the target without modifying the NAS.
2. Build GCC 14.2 `libstdc++` against that sysroot, with threads enabled,
   C `-fgnu89-inline` and C++ `-fno-gnu-unique`. The experiment used the
   GCC POSIX gthread header and staged the configured headers and runtime
   under `libstdcxx-threaded-v3/stage/usr`. Ensure threads are enabled and
   the runtime has no GNU unique symbols. The repository's
   [libstdc++ experiment](build-libstdcxx-experiment.sh) documents the
   configuration, but produces a build directory rather than the complete
   staged tree required by the daemon wrapper.
3. Build GCC 14.2 `libatomic` for the same sysroot and soft-float CPU with
   `libat_cv_have_ifunc=no`. Its shared library belongs under
   `libatomic-arm-build-v2/.libs`. The stock Debian ARM library is not a
   substitute: it was built for a newer CPU/runtime.
4. Build zlib 1.4 as ARM static library in `zlib-arm-build`, retaining its
   source at `zlib-source/zlib-1.4`. The repository includes
   [build-zlib-experiment.sh](build-zlib-experiment.sh).
5. Build OpenSSL 3.5.9 statically with `no-asm`, `no-async`, and `no-tests`,
   staging it under `openssl-arm-build-v2/stage/target`. The target libc's
   context functions are stubs; the experiment disabled async accordingly.
6. Build curl 8.23.0 statically against that OpenSSL and zlib, not host
   libraries. The recorded build disabled host pkg-config discovery, libpsl,
   Brotli and zstd, and did not build the curl executable or tests. Retain
   source at `curl-source/curl-8.23.0` and output at `curl-arm-build-v2`.
7. Build PCRE2 10.49 statically with the 32-bit library enabled, 8/16-bit
   libraries, JIT, tests and pcre2grep disabled. Place it in
   `pcre2-arm-build`.
8. Apply [wx-glibc25-round.patch](wx-glibc25-round.patch) to wxWidgets
   3.2.12. Build static, headless wx Base/Net with web requests and target
   curl, OpenSSL, zlib and the 32-bit PCRE2. The recorded configuration used
   `--disable-gui --disable-shared --enable-webrequest --with-libcurl
   --without-expat` and staged it under `wx-arm-build-v4/stage/target/wx`.
   Its `wx-config` uses container paths such as `/target/wx` and `/pcrebuild`.
9. Build Crypto++ at the pinned commit for the target C++ runtime, disabling
   assembly with `CRYPTOPP_DISABLE_ASM`. Stage its headers and static archive
   as `cryptopp-target/include` and `cryptopp-target/lib/libcrypto++.a`.
   Supply Boost 1.83 headers at `boost-target-headers/include` and a target
   CMake package configuration under `boost-target-headers/cmake`.
10. Build libmaxminddb 1.14.1 statically using
    [build-maxminddb.sh](build-maxminddb.sh), with the QNAP sysroot and a
    new output directory named `maxminddb-arm-build`. It stages headers and
    the archive under `stage/target/maxminddb`. The GeoIP database itself is
    a separate runtime input and is not included in the daemon.

The dependency build scripts are experimental; review their prerequisites
and output layouts before using them. The full preparation is not yet
automated or verified on a clean host. In particular, keep the target
`libgcc_s.so.1` and private `libstdc++` and `libatomic` with the build
inputs: the daemon needs compatible libraries at link time and the latter
two at runtime.

## Build and validate the daemon

Once the complete dependency tree exists, build from the repository root:

```sh
sh packaging/ts212/build-amuled.sh \
  /path/to/dependency-root /path/to/new-build-directory
```

The wrapper mounts target inputs read-only, configures the cross-toolchain,
and produces `src/amuled` under the build directory. It does not package or
deploy it. Re-run with the same paths for incremental builds; use a fresh
build directory when the dependency tree or image changes.

Before any deployment, inspect the ELF architecture, soft-float ABI,
interpreter, GLIBC symbol versions and complete dynamic dependency closure;
check that target code contains no unsupported CPU instructions. Run isolated
ARM emulation and appropriate functional tests. The known-good daemon
requires `/lib/ld-linux.so.3`, glibc 2.4 symbols, NAS `libgcc_s.so.1`, and
private `libstdc++` and `libatomic`. An ARM ELF header alone is not proof of
compatibility. Follow the [build notes](README.md) and
[QPKG instructions](../../README.md#qpkg) for packaging, CA trust and safe
deployment. The old runtime's 32-bit `time_t` remains a year-2038 limitation.
