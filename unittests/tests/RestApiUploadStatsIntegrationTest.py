#!/usr/bin/env python3
# Copyright (c) 2026 aMule Team
# SPDX-License-Identifier: GPL-2.0-or-later
"""The on-demand upload statistics: start, status, result file, cancel/delete and persistence.

Two shared files get all-time upload counters from a seeded known.met; a third one has never been
uploaded and must be left out. A stale upload_stats.dat.tmp from a "crash" must be removed at start.
"""
import os
import struct
import sys
import tempfile
import time
from pathlib import Path

from AllSearchIntegrationTest import free_ports, retry_port_collisions, running_daemon
from CancelCompletedIntegrationTest import md4
from DaemonConfig import daemon_env
from KnownHistoryIntegrationTest import known_met, known_record
from KnownMetKadAckIntegrationTest import uint32_tag
from RestApiEndpointsIntegrationTest import Api, check_error, wait_until, write_conf
from RestApiScalingIntegrationTest import shared_count
from RestApiSkeletonIntegrationTest import wait_listening

FT_ATTRANSFERRED, FT_ATREQUESTED, FT_ATACCEPTED, FT_ATTRANSFERREDHI = 0x50, 0x51, 0x52, 0x54
FT_LASTUPLOADED, FT_SHAREDSINCE = 0x55, 0x56
MTIME = 1767225600  # 2026-01-01T00:00:00Z
LAST_UPLOAD = 1797015820  # 2026-12-11T19:03:40Z
SHARED_SINCE = 1796411687  # 2026-12-04T19:14:47Z
BIG_NAME = 'Alice nel Paese Delle Meraviglie (1951).mkv'
ODD_NAME = 'quote"back\\slash \u00e8.avi'
FIELDS = {'name', 'size', 'uploaded', 'requests', 'accepted', 'last_uploaded_utc', 'shared_since_utc'}
ROUTES = (('GET', '/upload-stats/status'), ('GET', '/upload-stats'), ('POST', '/upload-stats'),
          ('POST', '/upload-stats/cancel'))


def seed(root):
    incoming = root / 'Incoming'
    incoming.mkdir(parents=True)
    (root / 'Temp').mkdir()
    records = []
    for name, data, tags in (
            (BIG_NAME, b'A' * 5000, [uint32_tag(FT_ATTRANSFERRED, 0x2345), uint32_tag(FT_ATTRANSFERREDHI, 1),
                                     uint32_tag(FT_ATREQUESTED, 239), uint32_tag(FT_ATACCEPTED, 230),
                                     uint32_tag(FT_LASTUPLOADED, LAST_UPLOAD),
                                     uint32_tag(FT_SHAREDSINCE, SHARED_SINCE)]),
            (ODD_NAME, b'B' * 3000, [uint32_tag(FT_ATTRANSFERRED, 100), uint32_tag(FT_ATREQUESTED, 2),
                                     uint32_tag(FT_ATACCEPTED, 1)])):
        path = incoming / name
        path.write_bytes(data)
        os.utime(path, (MTIME, MTIME))
        records.append(known_record(md4(data), name, len(data), last_seen=MTIME, extra_tags=tags))
    (incoming / 'never.bin').write_bytes(b'C' * 2000)
    (root / 'known.met').write_bytes(known_met(*records))
    (root / 'upload_stats.dat.tmp').write_bytes(b'left over by a crash')


def status(api):
    code, body, _ = api.get('/upload-stats/status')
    assert code == 200, (code, body)
    assert set(body) == {'status', 'started_utc', 'previous_started_utc', 'last_outcome'}, body
    assert body['status'] in ('NONE', 'IN PROGRESS', 'DONE'), body
    return body


def wait_settled(api):
    return wait_until(lambda: (s := status(api))['status'] != 'IN PROGRESS' and s, 'the calculation to end')


def check_result(root, api, started):
    code, body, response = api.get('/upload-stats')
    assert code == 200 and response.getheader('Content-Type') == 'application/json', (code, body)
    assert body['started_utc'] == started and body['count'] == 2, body
    assert isinstance(body['finished_utc'], str) and body['finished_utc'] >= started, body
    files = {f['name']: f for f in body['files']}
    assert set(files) == {BIG_NAME, ODD_NAME}, 'a never uploaded file was listed, or one is missing'
    for item in files.values():
        assert set(item) == FIELDS, item
    assert files[BIG_NAME] == {
        'name': BIG_NAME, 'size': 5000, 'uploaded': (1 << 32) + 0x2345, 'requests': 239, 'accepted': 230,
        'last_uploaded_utc': '2026-12-11T19:03:40Z', 'shared_since_utc': '2026-12-04T19:14:47Z'}, files[BIG_NAME]
    odd = files[ODD_NAME]
    assert (odd['size'], odd['uploaded'], odd['requests'], odd['accepted']) == (3000, 100, 2, 1), odd
    assert odd['last_uploaded_utc'] is None, odd
    assert (root / 'upload_stats.dat').is_file() and not (root / 'upload_stats.dat.tmp').exists()


def start(binary, root, ports):
    ec_port, peer_port, rest_port = ports
    return running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root), stop_timeout=60)


def run(binary):
    with tempfile.TemporaryDirectory(prefix='amule-rest-upload-stats-') as temp:
        root = Path(temp)
        seed(root)
        ports = free_ports(3, peer_index=1)
        rest_port = ports[2]
        write_conf(root, ports[0], ports[1], rest_port, UDPEnable=0)

        with start(binary, root, ports) as (proc, ec):
            wait_listening(rest_port, proc)
            wait_until(lambda: shared_count(ec) >= 3, 'three shared files', interval=0.5)
            assert not (root / 'upload_stats.dat.tmp').exists(), 'a stale .tmp survived the start'
            api = Api(rest_port)
            for method, path in ROUTES:
                check_error(api.call(method, path, token=False), 401)
                check_error(api.call(method, path + '?x=1'), 400)
            check_error(api.call('DELETE', '/upload-stats'), 405)

            assert status(api) == {'status': 'NONE', 'started_utc': None, 'previous_started_utc': None,
                                   'last_outcome': None}
            check_error(api.get('/upload-stats'), 404)
            code, body, _ = api.post('/upload-stats/cancel')
            assert code == 200 and body['status'] == 'NONE', body

            before = time.time()
            code, body, _ = api.post('/upload-stats')
            assert code == 202 and body['status'] in ('IN PROGRESS', 'DONE'), (code, body)
            first = wait_settled(api)
            assert first['status'] == 'DONE' and first['last_outcome'] is None, first
            assert first['started_utc'] == body['started_utc'], (first, body)
            assert time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(int(before))) <= first['started_utc']
            check_result(root, api, first['started_utc'])

            # Two starts at once: the second is refused while the first runs, or it ran after it.
            codes = [api.post('/upload-stats')[0], api.post('/upload-stats')[0]]
            assert codes[0] == 202 and codes[1] in (202, 409), codes
            again = wait_settled(api)
            assert again['status'] == 'DONE', again
            check_result(root, api, again['started_utc'])

            # Cancelling right after a start either stops it (old result kept) or, when the job already
            # finished, finds it idle and deletes the result.
            kept = again['started_utc']
            assert api.post('/upload-stats')[0] == 202
            code, body, _ = api.post('/upload-stats/cancel')
            assert code == 200 and body['status'] in ('DONE', 'NONE'), body
            if body['status'] == 'DONE':
                assert body['last_outcome'] == 'cancelled' and body['started_utc'] == kept, body
                check_result(root, api, kept)
            else:
                check_error(api.get('/upload-stats'), 404)
                assert api.post('/upload-stats')[0] == 202
            final = wait_settled(api)
            assert final['status'] == 'DONE', final
            persisted = final['started_utc']

        # The stored result survives a restart.
        with start(binary, root, ports) as (proc, ec):
            wait_listening(rest_port, proc)
            api = Api(rest_port)
            assert status(api)['status'] == 'DONE' and status(api)['started_utc'] == persisted
            # Cancel while idle deletes the result.
            code, body, _ = api.post('/upload-stats/cancel')
            assert code == 200 and body['status'] == 'NONE' and body['started_utc'] is None, body
            assert not (root / 'upload_stats.dat').exists()
            check_error(api.get('/upload-stats'), 404)
    print('REST API upload stats checks passed')


if __name__ == '__main__':
    retry_port_collisions(run, str(Path(sys.argv[1]).resolve()))
