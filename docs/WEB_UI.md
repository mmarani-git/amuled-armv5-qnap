# amuled Web UI

A small browser UI built into `amuled`. It is plain static files (HTML, CSS and JavaScript
modules): no server-side rendering, no framework, no build step, no third-party code and no
external fonts or images. The daemon serves it on the same port as the [REST API](REST_API.md)
and the browser does all the work, so there is no CORS and nothing to install on the client.
The UI modules and styles are compiled into the `amuled` binary together with 759 existing
flag PNGs (253 flags at three densities, 380120 source bytes). No artwork download is needed.

It needs the REST API to be enabled (`RestApiEnabled=1` and an EC password, see
[REST_API.md](REST_API.md)). English only.

## Opening it

Open `http://<host>:<RestApiPort>/` (default `http://127.0.0.1:4714/`). Log in with the EC
password (the same one `amulecmd` and `amulegui` use). The password check is a 3072-bit SRP
computation and can take several seconds on a NAS; the page says so while it waits.

**There is no TLS.** The password and the session token cross the network in clear text unless
you reach the daemon through an SSH tunnel (`ssh -L 4714:127.0.0.1:4714 nas`, then open
`http://127.0.0.1:4714/`) or a TLS reverse proxy. When the page is served over plain `http`
from a host that is not loopback, a warning banner says so and stays visible. (Chrome also logs
a harmless console message that the `Cross-Origin-Opener-Policy` header is ignored on such an
untrusted origin.)

## Views

* **Login**: password field, a "Checking password" message while the daemon verifies it (up to
  90 s are allowed), a generic message for a wrong password, a countdown when the address is
  locked out (`429`, from `Retry-After`) and an automatic retry when the daemon is busy (`503`).
  The token is kept only in `sessionStorage` (never `localStorage`, never in a URL or in the
  page), so it ends with the tab. **Log out** discards it in the browser; the daemon has no
  logout call, so a token also simply expires after one hour. When the daemon answers `401`
  (expired token, changed EC password, daemon restart) the UI returns to the login view with
  "Session expired, please log in again."
* **Status bar** (every view): download and upload rate, session and total downloaded/uploaded
  bytes, active uploads, downloading sources, waiting clients and whether Kad is connected
  (text plus a coloured dot).
* **Downloads** (`#/downloads`): the download queue with name, size, progress, speed, status,
  sources (transferring / total) and ETA. As in amulegui, the estimate uses the smoothed
  download rate; it shows Unknown when unavailable and is blank while the file is completing.
  Pause or Resume and Cancel per item. **Cancel
  asks for confirmation in an in-page dialog because it deletes the partial data.** When the
  daemon caps the list a notice shows how many are hidden.
* **Uploads** (`#/uploads`): the number of active uploads and the file, rate and session total
  of each. The flag/Details button beside a file opens a full-width row with the peer name,
  client software/version, address and port, rate and uploaded session bytes. Press Enter or
  Space to toggle it; expansion and keyboard focus follow that peer/file across refreshes and
  reordering, even when several peers download the same file. Flags estimate the IP's location,
  not a person's nationality. Unknown/disabled/unavailable GeoIP uses the unknown flag; the
  text button remains usable if images fail. Loaded-provider attribution appears below the
  table (including DB-IP/CC BY 4.0 links when applicable).
* **Search** (`#/search`): search text, network (Kad, eD2k global, eD2k local), file type,
  minimum and maximum size (KB, MB or GB; the minimum may not exceed the maximum) and minimum
  sources. The last form values are remembered for the tab (not the token). A running search is
  followed every 2 s; results appear with size, sources and complete sources, 50 at a time
  (**Load more**); selections survive Load more. **Download selected** adds the files one at a
  time (the API takes a single hash) and shows a result per row: queued, already in queue
  (`409`), not found (`404`, the search is gone) or the error. **Stop and clear** frees the search
  on the daemon. If a network is unavailable (for example Kad is not running) the daemon's
  message is shown.
* **Upload stats** (`#/upload-stats`): all-time upload statistics of the shared files that have
  uploaded at least one byte. Nothing is calculated until **Calculate upload stats** is pressed;
  a spinner shows while the daemon works (the previous result stays visible). The start time of
  the calculation behind the shown result is printed above the list. A calculation is stopped
  after 5 minutes. Each file is a card with its name, size, total
  uploaded, requests, upload ratio (uploaded / size), accepted requests, last upload and shared
  since (UTC). **Sort** (top right) picks any of these fields, ascending or descending; the default
  is total uploaded, descending. The sorting field appears first on each card. Sizes use
  1024-based B/KB/MB/GB/TB with two decimals.

Navigation uses top tabs and hash routes, works with the keyboard, marks the current tab with
`aria-current`, moves focus to the view heading on a change and announces action results in an
`aria-live=polite` region. Every input has a label. The layout is desktop first; under 640 px
the tables become stacked cards, controls are at least 44 px high, and colours follow
`prefers-color-scheme` (the palette meets WCAG AA contrast in both schemes,
`node scripts/webui-contrast.mjs`).

## Polling, and why it is cheap

The daemon is meant to run on small machines, so the UI asks for as little as possible:

| What | When |
|---|---|
| `GET /stats` | every 3 s, on every view |
| `GET /downloads` | every 3 s, only on the Downloads view |
| `GET /uploads` | every 3 s, only on the Uploads view |
| `GET /search` | every 2 s, only on the Search view and only while a search runs (one request when the view opens) |
| `GET /upload-stats` | when the Upload stats view opens and after a calculation (60 s timeout) |
| `POST /upload-stats` | only when Calculate is pressed (320 s timeout) |

Polling stops while the tab is hidden (`document.visibilityState`); when it becomes visible
again every active poll runs at once. A poll never starts while its previous request is still in
flight. Requests time out after 15 s, except login (90 s) and upload stats as noted above. After a network error the UI shows
"Connection lost, retrying", backs off exponentially (6, 12, 24, then 30 s) and returns to the
normal rhythm on the first success; on `503` it honours `Retry-After`. All timers stop on logout.
The server caches each answer for one second, so polling faster would not help.

## Limits

The UI shows what the API offers: at most 200 downloads, 100 uploads and 5000 search results.
Upload stats show at most what fits in 8 MiB. It has no server, live shared-file, general client-list, BitTorrent or statistics views, and no way to set
priorities, categories or preferences. One search at a time is owned by the API.

## Developing the UI

The files live in `webui/` and are embedded at build time. To iterate without rebuilding the
daemon, set `RestApiWebRoot=/path/to/webui` in `[ExternalConnect]` (see
[REST_API.md](REST_API.md)); the files are then read on every request. Everything below
`webui/` ships inside the binary, so tests and tools live elsewhere (`unittests/webui/`,
`scripts/`). Code must stay compatible with the daemon's CSP (`default-src 'none'; script-src
'self'; style-src 'self'; ...`): no inline script, style or event handlers, no `eval`, no other
origin. Data is put into the page only with `textContent`/attributes, never `innerHTML`.

The embedding step reads `src/icons/flags/` directly, without copying artwork or depending on
GUI bitmap code. `/ui/flags/it.png`, `it-2x.png` and `it-3x.png` serve the unchanged bytes from
`it.png`, `it@2x.png` and `it@3x.png`; these safe aliases do not relax asset path validation.
Only that exact embedded flag inventory is served in the `flags/` namespace, even with
`RestApiWebRoot`; arbitrary files in a development root's `flags/` directory are not served.
All other development assets still come exclusively from the development root. Adding or
removing a flag regenerates the embedded manifest; the 256 KiB **per-file** limit still applies.
See [artwork provenance and notices](../src/icons/ARTWORK.md); distributions retain
[`THIRDPARTY.md`](THIRDPARTY.md).

Files: `index.html`, `style.css`, `app.js` (bootstrap, router, session), `api.js` (fetch wrapper:
token, timeouts, error classes, `Retry-After`), `format.js`, `poller.js` (visibility-aware,
non-overlapping scheduler with backoff), `dom.js` (helpers, confirmation dialog) and
`views/{login,downloads,uploads,search,status}.js`.

### The dev fixture

`scripts/webui-dev-fixture.py` starts an isolated native `amuled` (from the build tree, inside
the build-host podman image with `--network host`; only loopback is used) with the REST API on
`127.0.0.1:14714`, the password `regression`, `RestApiWebRoot` pointing at `webui/`, three part
files, an upload slot held by a loopback peer and a loopback eD2k server that answers every
search with 120 results (use the `local` or `global` network; Kad is off). Run it, open
`http://127.0.0.1:14714/` and reload the page after each edit:

```
python3 scripts/webui-dev-fixture.py        # type "stop" / "start" / "quit" on stdin
```

### Tests

* Unit tests (Node's built-in runner, no packages) for `format.js`, `api.js`, `poller.js` and
  `upload-stats-sort.js`
  with a mock `fetch` and fake timers: `node --test 'unittests/webui/*.test.mjs'`, or the CTest
  `WebUiUnitTest` (registered when `node` is found).
* `RestApiStaticIntegrationTest` checks that every file under `webui/` is served correctly,
  embedded and from `RestApiWebRoot`, plus every flag alias against the checked-in PNG bytes,
  MIME, gzip/identity, ETags, HEAD, conditional requests and strict development-root handling.
* Embedded uploads in **Playwright**, against a real daemon (not the separate `src/webapi`
  UI): install `playwright` and its Chromium runtime in an external tools directory if missing
  (`npm install --prefix <tools> playwright`, `<tools>/node_modules/.bin/playwright install chromium`).
  Start an isolated fixture with an active loopback peer:

  ```sh
  python3 scripts/webui-dev-fixture.py --embedded --root .webui-browser-fixture \
    --no-podman /path/to/build/src/amuled
  ```

  Or omit `--no-podman` to use the documented build-host container. Add
  `--geoip-country IT` for a tiny deterministic offline MMDB (never for production).
  Run promptly after `READY`: the fixture's idle upload peer eventually times out;
  its `stop`/`start` commands reconnect it. Then run:

  ```sh
  NODE_PATH=<tools>/node_modules AMULE_EMBEDDED_URL=http://127.0.0.1:14714 \
    node unittests/browser-tests/embedded-uploads.cjs
  ```

  The test requires the current modules embedded in the binary, logs in with `regression`
  (`AMULE_EMBEDDED_PASSWORD` overrides it), checks the real authenticated uploads and PNG
  server (`AMULE_EMBEDDED_COUNTRY=it` additionally asserts a deterministic local MMDB result),
  then varies only API responses for known/unknown locations, same-file peers,
  reorder/removal, escaping and image failure. It checks keyboard/ARIA, focus/state,
  responsive details and real loaded PNGs at 1x/2x/3x. `AMULE_BROWSER_EXECUTABLE` selects an
  existing Linux Chromium; `PLAYWRIGHT_BROWSERS_PATH` selects an external Playwright runtime.
  `AMULE_BROWSER_OUTPUT` optionally saves screenshots. Stop the fixture with `quit`.
* End to end in a real headless browser: `node scripts/webui-e2e.mjs`. It starts the fixture,
  drives Chrome or Edge through `puppeteer-core` (install it with `npm install puppeteer-core`
  in a scratch directory and pass `--modules <dir>/node_modules`), checks login, status bar,
  views, actions, search, the offline banner, hidden-tab silence, request cadence, a phone and a
  desktop viewport and saves screenshots (`--shots DIR`). From WSL it can drive a Windows
  browser: its DevTools port is not reachable from WSL, so `scripts/webui-e2e-browser.mjs`
  bridges it through `powershell.exe` stdio.
* `node scripts/webui-contrast.mjs` prints the WCAG contrast ratios of the palette.
