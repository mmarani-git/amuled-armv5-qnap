#!/usr/bin/env python3
# Copyright (c) 2026 aMule Team
# SPDX-License-Identifier: GPL-2.0-or-later
"""Show that REST polling cost does not grow with the number of shared files.

Two daemons are started with the same two part files and one uploader, but a very different number
of shared files: many tiny files in the shared Incoming directory, hashed to completion. The same
polling then runs against both and the latency and resident memory are compared.

Limits: the files are tiny and sit in one directory, so this scales the per-file bookkeeping (known
files, hash index, share list) but not file sizes or directory depth. REST_SCALING_FILES (default
30000), REST_SCALING_ITERATIONS (default 100) and REST_SCALING_SMALL (default 20) change the sizes.
"""
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

from AllSearchIntegrationTest import C, free_ports, integer, retry_port_collisions, running_daemon
from CancelCompletedIntegrationTest import md4, part_met
from DaemonConfig import daemon_env
from RestApiEndpointsIntegrationTest import Api, check_download, wait_until, write_conf
from RestApiSkeletonIntegrationTest import wait_listening
from UploadSlotScopeIntegrationTest import OP_ACCEPTUPLOADREQ, Peer

BIG = int(os.environ.get('REST_SCALING_FILES', '30000'))
SMALL = int(os.environ.get('REST_SCALING_SMALL', '20'))
ITERATIONS = int(os.environ.get('REST_SCALING_ITERATIONS', '100'))
CACHED_REQUESTS = 200
CANARY = b'upload-canary ' * 300
ENDPOINTS = ('/stats', '/downloads', '/uploads')


def rss_kib(pid):
    for line in Path(f'/proc/{pid}/status').read_text().splitlines():
        if line.startswith('VmRSS:'):
            return int(line.split()[1])
    raise AssertionError('no VmRSS')


def shared_count(ec):
    _, tags = ec.call(C['EC_OP_STAT_REQ'], [integer(C['EC_TAG_DETAIL_LEVEL'], C['EC_DETAIL_FULL'])])
    return tags[C['EC_TAG_STATS_SHARED_FILE_COUNT']][0]


def summarize(samples):
    ordered = sorted(samples)
    return {'p50': statistics.median(ordered) * 1000, 'p95': ordered[int(len(ordered) * 0.95) - 1] * 1000,
            'max': ordered[-1] * 1000}


def timed(api, path):
    started = time.perf_counter()
    code, body, _ = api.get(path)
    elapsed = time.perf_counter() - started
    assert code == 200, (path, code, body)
    return elapsed, body


def fixture(binary, root, count):
    """Run one daemon with `count` shared files; return latency, RSS and EC numbers."""
    root.mkdir()
    incoming = root / 'Incoming'
    incoming.mkdir()
    (root / 'Temp').mkdir()
    (incoming / 'canary.bin').write_bytes(CANARY)
    for i in range(count - 1):
        (incoming / f'f{i:06d}.bin').write_bytes(b'%08d-' % i * 8)
    active = bytes(range(16, 32))
    for number, file_hash, name in (('001', active, 'active-one.bin'), ('002', bytes(range(40, 56)), 'two.bin')):
        (root / f'Temp/{number}.part').write_bytes(b'')
        (root / f'Temp/{number}.part.met').write_bytes(part_met(file_hash, name, 1 << 20, [(0, 1 << 20)]))
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port, UDPEnable=0, FilterLanIPs=0, MaxUpload=0,
               Address='127.0.0.1')
    result = {'files': count}
    with running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root),
                        stop_timeout=60) as (proc, ec):
        wait_listening(rest_port, proc)
        started = time.monotonic()
        wait_until(lambda: shared_count(ec) >= count, f'{count} shared files', timeout=1500, interval=2)
        result['hash_wait_s'] = time.monotonic() - started
        time.sleep(3)  # let the post-hash bookkeeping settle
        result['idle_rss_kib'] = rss_kib(proc.pid)
        api = Api(rest_port)
        peer = Peer('127.0.0.2', '127.0.0.1', peer_port, 'scaling-peer', md4(CANARY))
        try:
            assert peer.wait_for(OP_ACCEPTUPLOADREQ, 30), 'no upload slot'
            time.sleep(1.2)
            code, uploads, _ = api.get('/uploads')
            assert code == 200 and uploads['count'] == 1, uploads
            code, downloads, _ = api.get('/downloads')
            assert code == 200 and downloads['total'] == 2, downloads
            for item in downloads['downloads']:
                check_download(item)

            for path in ENDPOINTS:  # warm-up
                timed(api, path)
            before = rss_kib(proc.pid)
            uncached = {path: [] for path in ENDPOINTS}
            for _ in range(ITERATIONS):
                time.sleep(1.05)  # past the cache TTL: each call renders its body again
                for path in ENDPOINTS:
                    uncached[path].append(timed(api, path)[0])
            cached = {path: [timed(api, path)[0] for _ in range(CACHED_REQUESTS)] for path in ENDPOINTS}
            after = rss_kib(proc.pid)
            result['rss_before_kib'], result['rss_after_kib'] = before, after
            result['uncached'] = {path: summarize(v) for path, v in uncached.items()}
            result['cached'] = {path: summarize(v) for path, v in cached.items()}
        finally:
            peer.close()

        # For contrast: what the first GET_UPDATE of an EC connection (the full state) costs here.
        rss_pre = rss_kib(proc.pid)
        started = time.perf_counter()
        op, _ = ec.call_list(C['EC_OP_GET_UPDATE'], [integer(C['EC_TAG_DETAIL_LEVEL'], C['EC_DETAIL_INC_UPDATE'])])
        result['ec_get_update_ms'] = (time.perf_counter() - started) * 1000
        result['ec_get_update_rss_delta_kib'] = rss_kib(proc.pid) - rss_pre

        # The on-demand upload stats walk the whole share list in slices; they must finish, not time out.
        started = time.monotonic()
        code, body, _ = api.post('/upload-stats')
        assert code == 202, (code, body)
        state = wait_until(lambda: (s := api.get('/upload-stats/status')[1])['status'] != 'IN PROGRESS' and s,
                           'the upload stats', timeout=330, interval=0.2)
        result['upload_stats_s'] = time.monotonic() - started
        assert state['status'] == 'DONE' and state['last_outcome'] is None, state
        code, stats, _ = api.get('/upload-stats')
        assert code == 200 and stats['count'] == len(stats['files']), (code, stats)
    return result


def report(name, r):
    print(f'{name}: {r["files"]} shared files, hashed in {r["hash_wait_s"]:.0f} s, idle RSS '
          f'{r["idle_rss_kib"] / 1024:.1f} MiB')
    print(f'  RSS around {ITERATIONS * 3 + CACHED_REQUESTS * 3} polls: {r["rss_before_kib"]} -> '
          f'{r["rss_after_kib"]} KiB (delta {r["rss_after_kib"] - r["rss_before_kib"]} KiB)')
    for kind in ('uncached', 'cached'):
        for path in ENDPOINTS:
            s = r[kind][path]
            print(f'  {kind:8} {path:10} p50 {s["p50"]:.2f} ms  p95 {s["p95"]:.2f} ms  max {s["max"]:.2f} ms')
    print(f'  first EC GET_UPDATE of a connection: {r["ec_get_update_ms"]:.0f} ms, RSS delta '
          f'{r["ec_get_update_rss_delta_kib"]} KiB')
    print(f'  upload stats calculation: {r["upload_stats_s"]:.1f} s')


def run(binary):
    with tempfile.TemporaryDirectory(prefix='amule-rest-scaling-') as temp:
        root = Path(temp)
        small = fixture(binary, root / 'small', SMALL)
        big = fixture(binary, root / 'big', BIG)
    report('small fixture', small)
    report('big fixture', big)
    for kind in ('uncached', 'cached'):
        for path in ENDPOINTS:
            s, b = small[kind][path], big[kind][path]
            # Loose bounds: the point is the absence of a trend with the file count, not a benchmark.
            assert b['p50'] < max(3 * s['p50'], s['p50'] + 5), (kind, path, s, b)
            assert b['p95'] < max(4 * s['p95'], s['p95'] + 15), (kind, path, s, b)
    for r in (small, big):
        assert r['rss_after_kib'] - r['rss_before_kib'] < 4096, r
    assert abs((big['rss_after_kib'] - big['rss_before_kib']) -
               (small['rss_after_kib'] - small['rss_before_kib'])) < 4096
    print('REST API scaling checks passed')


if __name__ == '__main__':
    retry_port_collisions(run, str(Path(sys.argv[1]).resolve()))
