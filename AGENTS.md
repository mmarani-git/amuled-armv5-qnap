# AGENTS.md

Guidance for AI coding agents (and humans) working in this repository.

## What this is

A fork of [amule-org/amule](https://github.com/amule-org/amule) (base commit
`f8b9e90b782110fcdfc7310c3ff317e5481ec0c0`) for an ARMv5TE soft-float QNAP TS-212 NAS
(255 MiB RAM, glibc 2.5). Only the daemon `amuled` runs on the NAS. The owner decided **not** to
remove EC, `amulegui`, `amulecmd` or `amuleapi`: leave them and their `amule.conf` key names
unchanged so that merging from upstream stays simple. Prefer adding new files over editing files
that upstream changes often.

## Embedded REST API and web UI (this fork's main addition)

Code: `src/RestApi.cpp`, `src/RestApiHandlers.*`, `src/RestJson.h`, `src/AsioContextAccess.h`,
`src/WebUiAssets.h`, `webui/`, `scripts/embed-webui.py`. Docs: `docs/REST_API.md`,
`docs/WEB_UI.md`, the REST section of `docs/man/amuled.1.in`. Opt-in (`RestApiEnabled=0` by
default); nothing is allocated or bound when it is off.

Rules that must hold:

- **Cost never depends on the number of shared files.** No endpoint may iterate shared files or the
  waiting-client list. Handlers must be constant-time or bounded (caps, paging). The scaling test
  (`RestApiScalingIntegrationTest`) guards this. The only sanctioned exception is the on-demand
  upload-stats calculation (`src/UploadStatsJob.*`): its request waits while it walks the shared
  list in main-thread slices of 256 files, and a worker thread writes the result file that
  `GET /upload-stats` serves from an Asio thread.
- Threading: socket I/O runs on the daemon's existing Asio threads; handlers that read daemon
  state run on the main thread (`wxTheApp->CallAfter`) behind a ~1 s rendered-JSON cache. Never
  block the main thread on a socket, and never run the SRP password check on a service thread
  (it uses a dedicated worker, one at a time).
- Beast stays confined to `RestApi.cpp`/`RestApiHandlers.cpp`.
- Never log or echo passwords, MD5 digests, tokens or `Authorization` headers.
- JSON output must be valid UTF-8 and escaped (file names can contain arbitrary bytes).
- Any API change needs: tests, an update of `docs/REST_API.md` and the man page.
- Web UI: plain ES modules, **no framework, no build step, no CDN, no server-side rendering**.
  No inline script or style (the CSP is `default-src 'none'; script-src 'self'; ...`); build the DOM
  with `textContent`, never `innerHTML` with data. Poll only while the tab is visible and only
  what the current view needs. Every file under `webui/` is embedded in the binary (<= 256 KiB,
  names `[A-Za-z0-9._-]+`), so tests and dev tools live in `unittests/webui/` and `scripts/`,
  not under `webui/`. A new file needs a cmake re-run.

## Build and test

Daemon-only native build (see README for ARM):

```sh
cmake -S . -B build -DBUILD_MONOLITHIC=OFF -DBUILD_DAEMON=ON -DBUILD_REMOTEGUI=OFF \
  -DENABLE_INTEGRATION_TESTS=ON
cmake --build build --target amuled
ctest --test-dir build --output-on-failure -R 'RestApi|IndexedLoad|TimingDiagnostics'
```

- Integration tests are Python and need the `cryptography` package (they skip with exit 77
  otherwise). They start an isolated offline daemon (see `unittests/tests/DaemonConfig.py`).
- Web UI unit tests: `node --test 'unittests/webui/*.test.mjs'`. Browser end-to-end:
  `node scripts/webui-e2e.mjs` (needs Chrome or Edge and `puppeteer-core`; see `docs/WEB_UI.md`).
  Local UI development without rebuilding: `RestApiWebRoot=<repo>/webui` and
  `scripts/webui-dev-fixture.py`.
- Python 3 is required at build time (`scripts/embed-webui.py`).
- ARM cross-build notes: `packaging/ts212/README.md`. The daemon must not need symbols newer than
  glibc 2.5 and must keep linking the private libstdc++/libatomic shipped in the QPKG.
- On a shared machine run compiles with `nice -n 19 ionice -c 3` and one job.
- Formatting: `.clang-format` (CI uses clang-format 18). Format only the lines you change; do not
  reformat existing code.

## Operating the NAS

- Before restarting or replacing the daemon, back up `known.met`, `known2_64.met` and the settings
  (they hold the user's file hashes) and keep the previous binary for rollback.
- A graceful stop can take longer than the QPKG script's 30 s limit; wait for "shutdown completed".
- Never commit credentials: `ec-password`, `remote.conf` digests, `amule.conf` verifiers, backups.
- The REST API has no TLS; do not expose its port to the internet.

## Known issues

- The REST API has no server-side logout (tokens expire after one hour), and `DELETE /search`
  both stops and clears the search.
