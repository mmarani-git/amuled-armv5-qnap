# TS-212 private trial security review

Review date: 2026-11-23. Scope: the experimental private aMule deployment on
the user's TS-212, its launcher, and related NAS configuration. The review
was non-destructive and did not attempt exploitation, credential guessing, or
changes to NAS services. It is not a comprehensive security audit.

## High: root execution from a replaceable bundle path

The private trial's `start-private.sh` executes the bundle's `bin/amuled`
as the account invoking the launcher. On the inspected NAS, the daemon runs
as root and the bundle resides directly under `/share/MD0_DATA`, which is
world-writable and lacks the sticky bit. A local account able to write to
that parent could rename or replace the private bundle and obtain root
execution when an administrator next runs the launcher. The review did not
establish remote write access or attempt exploitation.

The production QPKG does not yet exist, so its exposure depends on its
eventual installation path, permissions, and service identity. Its design
must protect the executable and every writable parent against replacement by
untrusted users and should run the daemon with the least privileges the NAS
supports. Validate these properties on the actual installed package.

## Limitations

The trial uses a 32-bit `time_t` and is limited to experimental pre-2038
use. The daemon uses a private CA bundle that needs ongoing updates. The
dependency review was focused, not a full audit. Network-facing services,
protocol implementations, privilege boundaries and third-party components
require further assessment before any production release.
