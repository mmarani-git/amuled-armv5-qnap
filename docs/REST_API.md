# amuled REST API

A small HTTP/JSON API built into `amuled` (not `amuleapi`). It is meant for polling
clients on a small machine: its cost never depends on how many files are shared,
and it allocates and binds nothing unless it is enabled. EC, `amulegui`, `amulecmd`
and `amuleapi` are unaffected. Polling only: there are no streams or callbacks.

What it deliberately does not offer: shared-file listings, the waiting-client list,
general client listings, servers, BitTorrent, the statistics tree, per-file source
lists or part maps. Use EC for those. The one view of the shared files is the on-demand
[upload stats](#upload-stats) snapshot, calculated in the background and read from a file. Client details are exposed only for active uploads.

## Enabling it

In `amule.conf`, section `[ExternalConnect]`, then restart:

```
RestApiEnabled=1
RestApiAddress=127.0.0.1
RestApiPort=4714
```

The API refuses to start while the EC password is empty, on an invalid address or
when the port cannot be bound (the daemon keeps running and logs why).

**There is no TLS.** Passwords and tokens cross the network in clear text. Keep the
default loopback address and reach it through an SSH tunnel
(`ssh -L 4714:127.0.0.1:4714 nas`) or a TLS reverse proxy. A non-loopback address
is logged as a warning.

## Authentication

The EC password is verified once and traded for a bearer token.

```
$ curl -s -u any:EC_PASSWORD -X POST http://127.0.0.1:4714/login
{"token":"<64 hex digits>","expires_in":3600}
$ curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:4714/stats
```

`POST /login` takes HTTP Basic credentials (any user name) or a JSON body
`{"password":"..."}`. A JSON body may instead carry `{"password_md5":"<32 hex>"}`: the
MD5 digest that EC clients and their configuration files (such as `PasswordMD5` in
`remote.conf`) already hold. It is verified exactly like a password, so it is as
sensitive as the password itself. Tokens last one hour, at most 8 exist (the oldest is dropped),
and **all of them are revoked the moment the EC password changes**. Every other
request needs `Authorization: Bearer <token>` (401 otherwise).

The password check is a 3072-bit SRP computation, slow on small CPUs. It runs on a
short-lived dedicated thread, one at a time; the network threads never run it. A
login arriving while another is being checked gets `503` with `Retry-After: 1`.
Five failed logins per minute from one address lock that address out for a minute
(`429`, `Retry-After`).

## Common behaviour

* Responses are `application/json`, always valid UTF-8; file names with invalid
  bytes have them replaced by U+FFFD. Errors are `{"error":"..."}`.
* `GET` bodies are rendered at most once per second per endpoint and query and
  carry an `ETag`; `If-None-Match` gets `304`. `POST`/`DELETE` are never cached and
  drop the cached bodies. Data can therefore be up to about one second old.
* Limits: header 8 KiB (`431`), request body 16 KiB (`413`), query string 255
  bytes, response 64 KiB (8 MiB for `GET /upload-stats`), 16 simultaneous connections (a browser opens up to about 6; extra ones are closed), 100
  requests per connection, 10 s I/O timeout. A request the daemon's main thread
  cannot answer within 5 s gets `503` (`504` for a command, which may still apply).
* Hashes are exactly 32 hexadecimal digits (output is lower case). Unknown JSON
  fields, duplicate keys, trailing text, nested values and bad types are `400`.
* `404` unknown path, `405` wrong method (with `Allow`).
* Every JSON response carries `X-Content-Type-Options: nosniff` and, unless the
  endpoint sets its own, `Cache-Control: no-store`.

## Web UI (static files)

The daemon also serves a browser UI from the same port; see [WEB_UI.md](WEB_UI.md) for how to
use and develop it. It is plain static files (HTML,
JavaScript modules, CSS): no server-side rendering; all logic runs in the browser and talks
to the JSON API above. The static routes need no token (the login page has to load), touch
neither the main thread nor the login limiter, and expose no daemon data. They count toward
the per-connection request limit and the connection cap.

| Route | Serves |
|---|---|
| `GET`/`HEAD /` and `/index.html` | `webui/index.html` |
| `GET`/`HEAD /ui/<path>` | `webui/<path>`, for example `/ui/views/search.js` |

`index.html` refers to its assets by `/ui/...` paths and has no inline script or style.
Other methods get `405` (`Allow: GET, HEAD`); an unknown path gets the usual `404` JSON.
Only exact names match: the request path must consist of `[A-Za-z0-9._-]+` segments
without `..`; `%`-encoded, backslash, NUL, control, non-ASCII or doubled-slash paths are
`404` (nothing is decoded). The query string is ignored.

Headers: `Content-Type`, `ETag`, `Cache-Control: no-cache` (always revalidate; the files are
tiny and the ETag makes that cheap), `Vary: Accept-Encoding`, and on every static response
(errors included) `Content-Security-Policy: default-src 'none'; script-src 'self';
style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action
'none'; frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy:
no-referrer`, `Cross-Origin-Opener-Policy: same-origin`, `X-Frame-Options: DENY` and
`Permissions-Policy: interest-cohort=()`. The gzip bytes are sent with `Content-Encoding:
gzip` when `Accept-Encoding` allows it; otherwise the daemon inflates the asset for that one
response (nothing is cached). The ETag is the first 16 hex digits of the SHA-256 of the
file, quoted; the gzip representation has its own strong tag with a `-gzip` suffix
(`"0123456789abcdef-gzip"`). `If-None-Match` gets `304`.

### How the files are embedded

The files live in `webui/` in the source tree (every regular file below it, subdirectories
included; the list is not hard-coded). At build time `scripts/embed-webui.py` (Python 3,
which the build already requires) compresses each one (gzip level 9, mtime 0, so the output
is reproducible) into a generated C++ source (`webui_assets.cpp` in the build directory):
read-only byte arrays plus a table of path, mime type, sizes and ETag, so deployment is
the single `amuled` binary and the assets are not heap. The step reruns when a file
changes; the file list is globbed at every build, so adding or removing a file needs no
manual cmake run (if your generator does not honour `CONFIGURE_DEPENDS`, re-run cmake). The
build fails on a name outside `[A-Za-z0-9._-]+` per segment, a file over 256 KiB, a
symlink, or a missing `index.html`. Mime types: html, js (`text/javascript`), css, json,
svg, png, ico, txt, woff2; anything else is `application/octet-stream`.

### Developing the UI without rebuilding: `RestApiWebRoot`

`RestApiWebRoot=/path/to/webui` in `[ExternalConnect]` (default empty = embedded) makes the
daemon read the files from that directory on every request instead (a warning is logged at
start). Same name rules, same headers, regular files only, at most 256 KiB, no directory
listing, and a symlink whose target lies outside the directory is refused; files are served
uncompressed with an ETag of their content hash. If the path is not a directory the
embedded UI is used. Not available on Windows. For development only.

## Endpoints

### `GET /stats`
```
{"download_rate":0,"upload_rate":0,"session_downloaded":0,"session_uploaded":0,
 "total_downloaded":0,"total_uploaded":0,"active_uploads":0,"downloading_sources":0,
 "waiting_clients":0,"kad_connected":false}
```
Rates are bytes per second; totals include the current session.

### `GET /downloads`
Part files in the download queue; finished downloads are not listed.
```
{"total":1,"truncated":false,"downloads":[{"hash":"…","name":"…","size":N,
  "completed_size":N,"speed":N,"status":"downloading","sources":N,
  "transferring_sources":N,"priority":"normal"}]}
```
`status` is one of `downloading`, `waiting`, `paused`, `stopped`, `hashing`,
`completing`, `allocating`, `insufficient_space`, `error`, `unknown`. `priority` is
`auto`, `very_low`, `low`, `normal`, `high` or `very_high`. At most 200 items (and
about 40 KiB); `total` is the real count and `truncated` says the list was cut.

### `POST /downloads`
`{"hash":"<32 hex>","category":0}` (`category` optional, must exist) adds the file
from a result of an **open search** (any search the daemon holds). `202`
`{"hash":"…","status":"queued"}`; `404` `no open search holds this result`; `409`
already queued, shared or complete; `400` bad input or unknown category.

### `POST /downloads/{hash}/pause`, `/resume`, `/cancel`
No body. `200` `{"hash":"…","status":"paused"}` (`resume` reports the new state,
for example `waiting`). **`cancel` deletes the partial download and its part files**
(like Cancel in the GUI) and answers `{"hash":"…","status":"cancelled"}`. `404`
unknown hash; `409` finished, or (for `cancel`) hashing/completing; `400` bad hash.

### `GET /uploads`
Only the clients that currently hold an upload slot:
```
{"count":1,"truncated":false,"geoip_source":"dbip",
 "uploads":[{"hash":"…","name":"…","upload_rate":N,"session_uploaded":N,
  "client":{"id":"123","name":"…","software":"aMule …","address":"192.0.2.1",
    "port":4662,"country":"it"}}]}
```
`hash`/`name` are the file being uploaded. `count` is the real number of
uploaders; at most 100 are listed, within the roughly 40 KiB body budget.
`client.id` is an opaque decimal string identifying a client within this daemon
process, not a persistent identity; combine it with the file hash to key a UI row.
Peer name and software/version are limited to 256 characters each. `address`
is IPv4 or IPv6 text (empty when unavailable); `port` is the advertised peer
port, or zero when unknown. No reverse-DNS lookup is performed.

`country` is a lowercase country code or empty when unknown, disabled, or
unsupported by the build. It estimates the IP's location, not nationality.
`geoip_source` identifies the loaded database provider (`dbip`, `maxmind`,
`custom`, or empty when unavailable); custom-provider attribution remains the
operator's responsibility. The UI serves existing desktop PNG flags as static
resources under `/ui/flags/`, not inside this JSON.

Lookups reuse the shared configurable country cache: by default a fixed
3600-second TTL, 500 IPs, LRU eviction. The final active upload **or download**
transfer ending for an IP erases its country entry immediately; multiple
clients/directions sharing the IP keep it until the last transfer ends.
Rendered HTTP snapshots retain their ordinary one-second cache lifetime.
See [IP2Country.md](IP2Country.md) for settings and mmap memory behavior.

### Search
One search at a time is owned by the API.

`POST /search` with `{"q":"…"}` plus optional `"network"` (`kad` (default),
`global`, `local`), `"type"` (`any`, `audio`, `video`, `image`, `document`,
`program`, `archive`, `cdimage`), `"min_size"`, `"max_size"` (bytes, `min_size <=
max_size`), `"min_sources"` (integers). `q` is 1–255 bytes of text without control
characters. `202` `{"search_id":N}`. A previous API search is stopped and freed first.
`409` when the network is unavailable (Kad not running, eD2k not connected; the
current search is kept), `400` for invalid input or a core refusal (its message is
returned; the previous search is then already gone).

`GET /search?offset=0&limit=50` (`limit` 1–200):
```
{"search_id":N,"state":"running","query":"…","network":"kad","progress":0,
 "total":N,"offset":0,"limit":50,
 "results":[{"hash":"…","name":"…","size":N,"sources":N,"complete_sources":N}],
 "next_offset":50}
```
`state` is `none`, `running`, `done` or `failed` (the search vanished, for example
an EC client closed it). `total` is the number of stored results (the core keeps at
most 5000). Results are in arrival order, stable while the search lives; new
results are appended. `next_offset` is `null` on the last page, and a page may
end early to stay within the response size.

`DELETE /search` stops and frees the search; always `204`, also when none exists.

How it interacts with EC searches: the API search is **not** entered in EC's
20-search registry, so it never evicts an EC client's search and EC never evicts
it. It is visible in EC's search list and an EC client may close it. The eD2k
(`local`/`global`) search slot is shared daemon-wide, as in the core: starting an
eD2k search from the API stops an eD2k search still *running* for an EC client (its
results stay). The API search is freed when the API stops, so it is never saved
to `StoredSearches.met`.

### Upload stats
All-time upload statistics of the currently shared files, calculated on demand by a
background job and stored in the configuration directory. Only files with at least one
uploaded byte are listed. Nothing is recalculated unless a client asks.

`GET /upload-stats/status`, always `200`:
```
{"status":"DONE","started_utc":"2026-12-11T19:00:00Z","previous_started_utc":null,
 "last_outcome":null}
```
* `status` is `NONE` (no stored result), `IN PROGRESS` or `DONE` (a stored result exists).
* `started_utc`: for `IN PROGRESS` when the running calculation started, for `DONE` when
  the calculation that produced the stored result started; `null` for `NONE`.
* `previous_started_utc`: only while `IN PROGRESS`, the start of the stored result that
  stays available meanwhile, or `null`.
* `last_outcome`: how the last calculation of this daemon run ended when it did not
  complete: `cancelled`, `timeout` or `error`; `null` otherwise.

`POST /upload-stats` starts a calculation: `202` with the status (normally
`IN PROGRESS`). `409` if one is already running: at most one runs at a time.

`POST /upload-stats/cancel`: while a calculation runs, stops it; its partial output is
deleted and the previous result, if any, stays available. When none runs, deletes the
stored result (the status becomes `NONE`). `200` with the new status.

`GET /upload-stats` returns the stored result as written by the calculation, `404`
when there is none:
```
{"started_utc":"2026-12-11T19:00:00Z",
"files":[
{"name":"…","size":N,"uploaded":N,"requests":N,"accepted":N,
 "last_uploaded_utc":"2026-12-11T19:03:40Z","shared_since_utc":"2026-12-04T19:14:47Z"}
],"count":N,"finished_utc":"2026-12-11T19:00:02Z"}
```
`uploaded`, `requests` and `accepted` are the all-time counters kept in `known.met`;
the two times are `null` when unknown. The order of `files` is unspecified; clients sort.

How it works: the calculation reads the shared-file list on the main thread in slices of
256 files (each O(log n + 256), resumed after the last file hash, so files added or
removed meanwhile do not upset it) and a single worker thread writes
`upload_stats.dat.tmp` in the configuration directory. When it completes, an existing
`upload_stats.dat` is deleted and the `.tmp` is renamed to it. A calculation that takes
more than 5 minutes is stopped exactly like a cancel (`last_outcome` `timeout`); one whose
output would pass 8 MiB stops with `error`. A `.tmp` left by a crash is deleted when the API
starts, and a running calculation is cancelled when the API stops. The stored result
survives restarts.

## Cost rules

No request iterates the shared files or the waiting-client list. The upload-stats
calculation is the one deliberate exception, and it runs outside any request, in bounded
main-thread slices (see above).

| Endpoint | Touches | Cost |
|---|---|---|
| `/stats` | global counters | O(1) |
| `/downloads` | download queue, O(1) getters per part file | O(queue), 200 items |
| `/uploads` | uploading list under its lock; country lookup after unlocking | O(upload slots), 100 items; bounded result cache |
| `GET /search` | one page of the result vector | O(limit) |
| `POST /search` | the core's search start | as EC |
| `POST /downloads` | open search results, queue, shared hash map | O(results in open searches, at most 5000 each) |
| `…/pause` `/resume` `/cancel` | download queue lookup by hash | O(queue) |
| `GET /upload-stats/status` | job state, one `fopen` | O(1), on an Asio thread |
| `POST /upload-stats`, `…/cancel` | job state; cancel waits for the worker to drop its file | O(1) |
| `GET /upload-stats` | reads the stored file | O(file), at most 8 MiB, on an Asio thread |

Requests other than the upload-stats status and result are handled on the main thread, so polling faster than once a second
costs only the cache lookup.
