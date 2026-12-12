#!/usr/bin/env python3
# Copyright (c) 2026 aMule Team
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the REST API endpoints of amuled: downloads, uploads, search, login and EC coexistence.

The search cases use a loopback eD2k server for real results; the download cases use part-file
fixtures; the upload case uses a loopback peer that holds an upload slot.
"""
import hashlib
import json
import re
import socket
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

from AllSearchIntegrationTest import (C, EC, exact, free_ports, integer, retry_port_collisions,
                                      running_daemon, tag)
from CancelCompletedIntegrationTest import DONE_DATA, md4, part_met
from DaemonConfig import EC_PASSWORD, daemon_env, write_amule_conf
from GeoIPFixture import country_database
from RestApiSkeletonIntegrationTest import basic, raw, request, wait_listening
from ShareWatcherMoveIntegrationTest import wait_shared
from UploadSlotScopeIntegrationTest import OP_ACCEPTUPLOADREQ, Peer

STATUSES = {'downloading', 'waiting', 'paused', 'stopped', 'hashing', 'completing', 'error',
            'insufficient_space', 'allocating', 'completed', 'unknown'}
DOWNLOAD_FIELDS = {'hash', 'name', 'size', 'completed_size', 'speed', 'status', 'sources',
                   'transferring_sources', 'priority', 'eta_seconds'}
RESULT_FIELDS = {'hash', 'name', 'size', 'sources', 'complete_sources'}
RESULT_COUNT = 120


class Api:
    """A logged-in REST client. Every body must be strict UTF-8 JSON."""

    def __init__(self, port, password=EC_PASSWORD):
        self.port = port
        response, body = request(port, 'POST', '/login', {'Authorization': basic(password)})
        assert response.status == 200, body
        self.token = json.loads(body)['token']

    def call(self, method, path, body=None, headers=None, token=True):
        headers = dict(headers or {})
        if token:
            headers['Authorization'] = 'Bearer ' + self.token
        if isinstance(body, (dict, list)):
            body = json.dumps(body)
            headers.setdefault('Content-Type', 'application/json')
        response, data = request(self.port, method, path, headers, body)
        parsed = json.loads(data.decode('utf-8')) if data else None  # strict UTF-8
        return response.status, parsed, response

    def get(self, path, **kw):
        return self.call('GET', path, **kw)

    def post(self, path, body=None, **kw):
        return self.call('POST', path, body, **kw)

    def delete(self, path, **kw):
        return self.call('DELETE', path, **kw)


class Raw(str):
    """A name whose bytes are written to a part file as they are."""

    def __new__(cls, data):
        obj = super().__new__(cls, data.decode('latin-1'))
        obj.data = data
        return obj

    def encode(self, *args, **kwargs):
        return self.data


def write_conf(root, ec_port, peer_port, rest_port, *, ec_password=EC_PASSWORD, **emule):
    write_amule_conf(root, ec_port, Port=peer_port, **emule, sections={'ExternalConnect': {
        'AcceptExternalConnections': 1, 'ECAddress': '127.0.0.1', 'ECPort': ec_port,
        'ECPassword': hashlib.md5(ec_password.encode()).hexdigest(),
        'RestApiEnabled': 1, 'RestApiAddress': '127.0.0.1', 'RestApiPort': rest_port}})


def wait_until(check, what, timeout=30, interval=0.2):
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        assert time.monotonic() < deadline, f'timed out waiting for {what}'
        time.sleep(interval)


def check_error(result, status, fragment=None):
    code, body, _ = result
    assert code == status, (code, body, status)
    assert set(body) == {'error'} and isinstance(body['error'], str), body
    if fragment:
        assert fragment in body['error'], body


def check_download(item):
    assert set(item) == DOWNLOAD_FIELDS, item
    assert re.fullmatch('[0-9a-f]{32}', item['hash']), item
    assert isinstance(item['name'], str) and item['status'] in STATUSES, item
    for key in ('size', 'completed_size', 'speed', 'sources', 'transferring_sources'):
        assert type(item[key]) is int and item[key] >= 0, item
    assert item['priority'] in {'auto', 'very_low', 'low', 'normal', 'high', 'very_high'}, item
    eta = item['eta_seconds']
    assert eta is None or (type(eta) is int and eta >= 0), item


def downloads(api):
    code, body, response = api.get('/downloads')
    assert code == 200 and response.getheader('Content-Type') == 'application/json', (code, body)
    assert set(body) == {'total', 'truncated', 'downloads'}, body
    assert body['total'] == len(body['downloads']) and body['truncated'] is False, body
    for item in body['downloads']:
        check_download(item)
    return {item['hash']: item for item in body['downloads']}


def check_common_errors(api, port):
    """Authentication, method and size handling shared by every new route."""
    for method, path in (('GET', '/downloads'), ('POST', '/downloads'), ('GET', '/uploads'),
                         ('GET', '/search'), ('POST', '/search'), ('DELETE', '/search'),
                         ('POST', '/downloads/' + '0' * 32 + '/pause')):
        check_error(api.call(method, path, '{}' if method == 'POST' else None, token=False), 401)
        bad = api.call(method, path, '{}' if method == 'POST' else None, headers={
            'Authorization': 'Bearer ' + '1' * 64}, token=False)
        check_error(bad, 401)
    for method, path, allow in (('POST', '/uploads', 'GET'), ('DELETE', '/uploads', 'GET'),
                                ('PUT', '/search', 'DELETE, GET, POST'),
                                ('DELETE', '/downloads', 'GET, POST'),
                                ('GET', '/downloads/' + '0' * 32 + '/cancel', 'POST'),
                                ('POST', '/stats', 'GET')):
        code, body, response = api.call(method, path, '{}' if method in ('POST', 'PUT') else None)
        assert code == 405, (method, path, code)
        assert sorted(response.getheader('Allow').split(', ')) == sorted(allow.split(', ')), (
            path, response.getheader('Allow'))
        assert 'error' in body
    for path in ('/downloads/' + '0' * 32, '/downloads/' + '0' * 32 + '/other', '/search/results',
                 '/nothing'):
        check_error(api.post(path, '{}'), 404)
    out = raw(port, b'POST /downloads HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer ' +
              api.token.encode() + b'\r\nContent-Length: 20000\r\n\r\n')
    assert out.startswith(b'HTTP/1.1 413'), out[:40]
    out = raw(port, b'POST /search HTTP/1.1\r\nHost: x\r\nContent-Length: 20000\r\n\r\n')
    assert out.startswith(b'HTTP/1.1 413') or out.startswith(b'HTTP/1.1 401'), out[:40]


def case_downloads(binary, root):
    root.mkdir()
    for d in ('Incoming', 'Temp'):
        (root / d).mkdir()
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port, UDPEnable=0)
    done_hash = md4(DONE_DATA)
    (root / 'Temp/001.part').write_bytes(DONE_DATA)
    (root / 'Temp/001.part.met').write_bytes(part_met(done_hash, 'finished.bin', len(DONE_DATA)))
    active = bytes(range(16, 32))
    weird = bytes(range(32, 48))
    odd_name = b'q"uo\\te <\xc3\xbcn\xc3\xaf>\xff\xfe.bin'
    for number, file_hash, name, size in (('002', active, 'active.bin', 1 << 20),
                                          ('003', weird, Raw(odd_name), 2 << 20)):
        (root / f'Temp/{number}.part').write_bytes(b'')
        (root / f'Temp/{number}.part.met').write_bytes(part_met(file_hash, name, size, [(0, size)]))

    with running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root)) as (proc, ec):
        wait_listening(rest_port, proc)
        api = Api(rest_port)
        check_common_errors(api, rest_port)

        def listing():
            found = downloads(api)
            return found if active.hex() in found and weird.hex() in found else None
        found = wait_until(listing, 'both part files in /downloads')
        wait_until(lambda: 'Finished downloading' in (root / 'logfile').read_text(errors='replace'),
                   'the complete part file to finish')
        found = downloads(api)
        assert done_hash.hex() not in found, 'a completed download was listed'
        assert set(found) == {active.hex(), weird.hex()}, found
        item = found[active.hex()]
        assert item['name'] == 'active.bin' and item['size'] == 1 << 20 and item['completed_size'] == 0, item
        assert item['status'] in ('waiting', 'downloading', 'paused', 'hashing'), item
        assert item['eta_seconds'] is None, item  # Offline: no rate to estimate from.
        # Awkward bytes in a name: still strict UTF-8 JSON (Api.call decoded it strictly), quotes
        # and backslashes survive, and the invalid bytes were replaced or repaired.
        assert found[weird.hex()]['name'].startswith('q"uo\\te <'), found[weird.hex()]['name']

        # ETag on a cached GET.
        code, _, response = api.get('/downloads')
        etag = response.getheader('ETag')
        code, body, response = api.get('/downloads', headers={'If-None-Match': etag})
        assert code in (304, 200)
        if code == 304:
            assert body is None

        # Argument checking.
        for bad in ('', '0' * 31, '0' * 33, 'g' * 32, '../' + '0' * 29, active.hex() + '/x'):
            check_error(api.post(f'/downloads/{bad}/pause'), 400 if bad and '/' not in bad else 404)
        check_error(api.post('/downloads/' + 'ab' * 16 + '/pause'), 404, 'no such download')
        check_error(api.post('/downloads/' + active.hex() + '/pause', '{"x":1}'), 400)
        check_error(api.post('/downloads/' + done_hash.hex() + '/pause'), 409)
        check_error(api.post('/downloads/' + done_hash.hex() + '/cancel'), 409)
        assert (root / 'Incoming' / 'finished.bin').read_bytes() == DONE_DATA

        # pause / resume are reflected at once (a command drops the cached bodies).
        path = f'/downloads/{active.hex()}'
        code, body, _ = api.post(path + '/pause')
        assert code == 200 and set(body) == {'hash', 'status'} and body['hash'] == active.hex(), body
        assert body['status'] == 'paused' == downloads(api)[active.hex()]['status']
        code, body, _ = api.post(path + '/pause')  # idempotent
        assert code == 200 and body['status'] == 'paused', body
        code, body, _ = api.post(path + '/resume')
        assert code == 200 and body['status'] in ('waiting', 'downloading'), body
        assert downloads(api)[active.hex()]['status'] == body['status']

        # cancel deletes the partial download and its files.
        assert (root / 'Temp/002.part.met').exists()
        code, body, _ = api.post(path + '/cancel')
        assert code == 200 and body == {'hash': active.hex(), 'status': 'cancelled'}, body
        assert active.hex() not in downloads(api)
        wait_until(lambda: not list((root / 'Temp').glob('002.part*')), 'part files removed')
        check_error(api.post(path + '/cancel'), 404)
        assert weird.hex() in downloads(api), 'cancel removed the wrong download'
        assert ec.call(C['EC_OP_STAT_REQ'])[0] == C['EC_OP_STATS']
        _, rows = ec.call(C['EC_OP_GET_DLOAD_QUEUE'])
        assert C['EC_TAG_PARTFILE'] in rows


class Ed2kServer:
    """Loopback eD2k server: accepts the login and answers every search with fixed results."""

    def __init__(self):
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(1)
        self.listener.settimeout(60)
        self.port = self.listener.getsockname()[1]
        self.queries = []
        self.results = [self.record(i) for i in range(RESULT_COUNT)]
        self.hashes = [hashlib.md5(b'result-%d' % i).digest() for i in range(RESULT_COUNT)]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    @staticmethod
    def record(i):
        name = (b'inval\xffid\xfe-%03d.bin' % i) if i == 7 else b'fixture-%03d.bin' % i
        tags = (b'\x02\x01\x00\x01' + struct.pack('<H', len(name)) + name
                + b'\x03\x01\x00\x02' + struct.pack('<I', 4096 + i)
                + b'\x03\x01\x00\x15' + struct.pack('<I', 1 + i % 7)
                + b'\x03\x01\x00\x30' + struct.pack('<I', i % 3))
        return hashlib.md5(b'result-%d' % i).digest() + struct.pack('<IHI', 0, 0, 4) + tags

    def serve(self):
        try:
            with self.listener.accept()[0] as peer:
                peer.settimeout(120)
                while True:
                    _, length = struct.unpack('<BI', exact(peer, 5))
                    packet = exact(peer, length)
                    if packet[0] == 1:  # OP_LOGINREQUEST
                        body = b'\x40' + struct.pack('<II', 0x12345678, 0)
                        peer.sendall(struct.pack('<BI', 0xe3, len(body)) + body)
                    elif packet[0] == 0x16:  # OP_SEARCHREQUEST
                        self.queries.append(packet[1:])
                        body = b'\x33' + struct.pack('<I', len(self.results)) + b''.join(self.results)
                        peer.sendall(struct.pack('<BI', 0xe3, len(body)) + body)
        except (EOFError, OSError):
            pass


def ec_search_ids(ec):
    op, tags = ec.call_list(C['EC_OP_SEARCH_LIST'])
    assert op == C['EC_OP_SEARCH_LIST'], op
    return {int.from_bytes(value, 'big') for name, value, _ in tags if name == C['EC_TAG_SEARCH_ID']}


def search_page(api, query=''):
    code, body, _ = api.get('/search' + query)
    assert code == 200, (code, body)
    assert {'state', 'total', 'offset', 'limit', 'next_offset', 'results'} <= set(body), body
    for result in body['results']:
        assert set(result) == RESULT_FIELDS, result
        assert re.fullmatch('[0-9a-f]{32}', result['hash']), result
    return body


def case_search(binary, root):
    root.mkdir()
    for d in ('Incoming', 'Temp'):
        (root / d).mkdir()
    ec_port, peer_port, udp_port, rest_port = free_ports(4, udp_indices=(2,), peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port, UDPPort=udp_port, ConnectToKad=0, ConnectToED2K=1,
               FilterLanIPs=0)
    server = Ed2kServer()
    with running_daemon(binary, root, (ec_port, peer_port, udp_port), env=daemon_env(root),
                        server_udp=True) as (proc, ec):
        wait_listening(rest_port, proc)
        api = Api(rest_port)
        check_common_errors(api, rest_port)

        # Nothing started yet.
        body = search_page(api)
        assert body['state'] == 'none' and body['total'] == 0 and body['results'] == []
        assert body['next_offset'] is None and body['search_id'] is None, body
        code, _, _ = api.delete('/search')
        assert code == 204, 'DELETE with no search must be idempotent'

        # Request validation: nothing here reaches the core.
        for payload in ('', 'not json', '[]', '{}', '{"q":""}', '{"q":"   "}', '{"q":5}', '{"q":null}',
                        '{"q":"a","q":"b"}', '{"q":"a","bogus":1}', '{"q":"' + 'a' * 256 + '"}',
                        '{"q":"a\\u0001b"}', '{"q":"ok","network":"lan"}', '{"q":"ok","network":3}',
                        '{"q":"ok","type":"audi0"}', '{"q":"ok","type":5}',
                        '{"q":"ok","min_size":-1}', '{"q":"ok","min_size":1.5}',
                        '{"q":"ok","min_size":"5"}', '{"q":"ok","min_size":9999999999999999999999}',
                        '{"q":"ok","min_size":10,"max_size":5}', '{"q":"ok","min_sources":-2}',
                        '{"q":"ok","min_sources":4294967296}', '{"q":"ok"} trailing',
                        '{"q":"ok","extra":{"a":1}}'):
            check_error(api.post('/search', payload), 400)
        # A single bad UTF-8 byte in the query is refused as well.
        check_error(api.post('/search', b'{"q":"bad\xff"}'), 400)

        # Kad is not running (disabled in this fixture): refused with the core's reason.
        check_error(api.post('/search', {'q': 'ubuntu linux'}), 409, 'Kad')
        check_error(api.post('/search', {'q': 'ubuntu linux', 'network': 'kad'}), 409, 'Kad')
        # No eD2k connection yet.
        check_error(api.post('/search', {'q': 'ubuntu', 'network': 'local'}), 409, 'eD2k')
        check_error(api.post('/search', {'q': 'ubuntu', 'network': 'global'}), 409, 'eD2k')
        assert search_page(api)['state'] == 'none', 'a refused start must leave no search'

        # An EC client's own search must survive everything the REST API does below.
        assert ec.call(C['EC_OP_SERVER_ADD'], [tag(C['EC_TAG_SERVER_ADDRESS'],
                       f'localhost:{server.port}'.encode() + b'\0', 6)])[0] == C['EC_OP_NOOP']
        assert ec.call(C['EC_OP_SERVER_CONNECT'])[0] == C['EC_OP_NOOP']
        ec_sid = wait_until(lambda: ec_try_start(ec), 'the eD2k connection', timeout=30)
        wait_until(lambda: ec.progress(ec_sid)[C['EC_TAG_SEARCH_LIFECYCLE_STATE']][0] == 2, 'EC search')
        assert ec_search_ids(ec) == {ec_sid}

        # A local search from the API: 202 and a search id that EC can see too.
        code, body, _ = api.post('/search', {'q': 'fixture', 'network': 'local', 'min_size': 1,
                                             'max_size': 1 << 30, 'min_sources': 1})
        assert code == 202 and set(body) == {'search_id'} and type(body['search_id']) is int, body
        first_id = body['search_id']
        assert first_id != ec_sid and ec_search_ids(ec) == {ec_sid, first_id}
        page = wait_until(lambda: (lambda p: p if p['state'] == 'done' else None)(search_page(api)),
                          'the search to finish')
        assert page['search_id'] == first_id and page['total'] == RESULT_COUNT, page
        assert page['offset'] == 0 and page['limit'] == 50 and len(page['results']) == 50, page
        assert page['next_offset'] == 50, page
        assert server.queries, 'the server never saw the query'

        # Paging: stable order, no gaps, bounds checked.
        seen = []
        offset = 0
        while offset is not None:
            body = search_page(api, f'?offset={offset}&limit=40')
            assert body['total'] == RESULT_COUNT and body['offset'] == offset and body['limit'] == 40
            seen.extend(body['results'])
            offset = body['next_offset']
            assert offset is None or offset == body['offset'] + 40
        assert len(seen) == RESULT_COUNT and len({r['hash'] for r in seen}) == RESULT_COUNT
        assert {r['hash'] for r in seen} == {h.hex() for h in server.hashes}
        assert [r['hash'] for r in seen[:50]] == [r['hash'] for r in page['results']], 'order not stable'
        by_hash = {r['hash']: r for r in seen}
        sample = by_hash[server.hashes[3].hex()]
        assert sample == {'hash': server.hashes[3].hex(), 'name': 'fixture-003.bin', 'size': 4099,
                          'sources': 4, 'complete_sources': 0}, sample
        assert by_hash[server.hashes[7].hex()]['name'].startswith('inval'), 'invalid UTF-8 name lost'
        assert search_page(api, '?offset=200')['results'] == []
        tail = search_page(api, '?offset=119&limit=200')
        assert len(tail['results']) == 1 and tail['next_offset'] is None
        assert search_page(api, '?offset=1000000')['next_offset'] is None
        for query in ('?limit=0', '?limit=201', '?limit=-1', '?limit=x', '?offset=-1', '?offset=1000001',
                      '?offset=1&offset=2', '?bogus=1', '?limit', '?limit=5&', '?limit=%35'):
            check_error(api.get('/search' + query), 400)
        code, _, response = api.get('/search?limit=1')
        assert response.getheader('ETag')

        # Replacing the search frees the old one: its id disappears from EC's list, the new one is
        # there, and the EC client's own search is untouched.
        code, body, _ = api.post('/search', {'q': 'fixture two', 'network': 'local'})
        assert code == 202 and body['search_id'] != first_id, body
        second_id = body['search_id']
        ids = ec_search_ids(ec)
        assert first_id not in ids and ids == {ec_sid, second_id}, ids
        wait_until(lambda: search_page(api)['state'] == 'done', 'the second search')
        assert search_page(api)['search_id'] == second_id
        assert ec.progress(ec_sid)[C['EC_TAG_SEARCH_LIFECYCLE_STATE']][0] == 2
        op, tags = ec.call(C['EC_OP_SEARCH_RESULTS'], [integer(C['EC_TAG_SEARCH_ID'], ec_sid)])
        assert op != C['EC_OP_FAILED'] and C['EC_TAG_SEARCHFILE'] in tags, 'EC results were disturbed'

        # POST /downloads from an open search result.
        target = server.hashes[5]
        check_error(api.post('/downloads', {'hash': target.hex(), 'category': 1}), 400, 'category')
        check_error(api.post('/downloads', {'hash': 'ab' * 16}), 404, 'no open search holds')
        for payload in ('', '{}', '{"hash":5}', '{"hash":"' + '0' * 31 + '"}', '{"hash":"' + 'z' * 32 + '"}',
                        '{"hash":"' + target.hex() + '","x":1}', '{"hash":["' + target.hex() + '"]}',
                        '{"hash":"' + target.hex() + '","category":-1}',
                        '{"hash":"' + target.hex() + '","category":"0"}', '[]', 'nope',
                        '{"hash":"../' + '0' * 29 + '"}'):
            check_error(api.post('/downloads', payload), 400)
        code, body, _ = api.post('/downloads', {'hash': target.hex().upper(), 'category': 0})
        assert code == 202 and body == {'hash': target.hex(), 'status': 'queued'}, body
        found = wait_until(lambda: downloads(api).get(target.hex()), 'the new download in /downloads')
        assert found['name'] == 'fixture-005.bin' and found['size'] == 4101, found
        check_error(api.post('/downloads', {'hash': target.hex()}), 409, 'already')

        # The download added from a result is controllable; cancel removes its part files.
        path = f'/downloads/{target.hex()}'
        assert api.post(path + '/pause')[1]['status'] == 'paused'
        assert downloads(api)[target.hex()]['status'] == 'paused'
        assert api.post(path + '/resume')[0] == 200
        assert any((root / 'Temp').glob('*.part.met')), 'no part file for the added download'
        assert api.post(path + '/cancel')[1]['status'] == 'cancelled'
        assert target.hex() not in downloads(api)
        wait_until(lambda: not list((root / 'Temp').glob('*.part*')), 'part files removed by cancel')

        # DELETE /search stops and frees; repeating it is harmless.
        assert api.delete('/search')[0] == 204
        assert second_id not in ec_search_ids(ec) and ec_sid in ec_search_ids(ec)
        assert api.delete('/search')[0] == 204
        body = search_page(api)
        assert body['state'] == 'none' and body['total'] == 0 and body['results'] == []
        # The core looks in every open search, so the EC client's search (same server answer) still
        # serves the hash although the REST search is gone.
        assert api.post('/downloads', {'hash': target.hex()})[0] == 202
        assert api.post(f'/downloads/{target.hex()}/cancel')[0] == 200

        # A running search can be replaced or deleted too (the server answers at once here, so
        # start and delete back to back).
        for kind in ('any', 'video', 'cdimage'):
            assert api.post('/search', {'q': 'again', 'network': 'local', 'type': kind})[0] == 202
        assert api.delete('/search')[0] == 204
        assert ec_search_ids(ec) == {ec_sid}
        assert ec.call(C['EC_OP_STAT_REQ'])[0] == C['EC_OP_STATS']

        # Shutdown with a REST-owned search still alive must be clean and leave nothing behind.
        assert api.post('/search', {'q': 'leftover', 'network': 'local'})[0] == 202
        ec.sock.close()
        proc.terminate()
        assert proc.wait(timeout=20) == 0
        stored = (root / 'StoredSearches.met')
        if stored.exists():
            assert b'leftover' not in stored.read_bytes(), 'the REST search was persisted'


def ec_try_start(ec):
    request_tag = tag(C['EC_TAG_SEARCH_TYPE'], bytes([C['EC_SEARCH_LOCAL']]), 2, [
        tag(C['EC_TAG_SEARCH_NAME'], b'ecowned\0', 6), tag(C['EC_TAG_SEARCH_FILE_TYPE'], b'\0', 6)])
    op, tags = ec.call(C['EC_OP_SEARCH_START'], [request_tag])
    return tags[C['EC_TAG_SEARCH_ID']][0] if op == C['EC_OP_STRINGS'] else None


def case_uploads(binary, root):
    root.mkdir()
    for d in ('Incoming', 'Temp'):
        (root / d).mkdir()
    (root / 'Incoming' / 'shared.bin').write_bytes(bytes(range(256)) * 4096)
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port, UDPEnable=0, FilterLanIPs=0, MaxUpload=0,
               Address='127.0.0.1')
    with running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root)) as (proc, ec):
        wait_listening(rest_port, proc)
        api = Api(rest_port)
        file_hash = wait_shared(proc, ec, ['shared.bin'], 60)['shared.bin']

        code, body, response = api.get('/uploads')
        assert code == 200 and body == {
            'uploads': [], 'count': 0, 'truncated': False, 'geoip_source': ''}, body
        assert response.getheader('Content-Type') == 'application/json'
        check_error(api.get('/uploads?x=1'), 400)

        peer = Peer('127.0.0.2', '127.0.0.1', peer_port, 'identity-canary', file_hash)
        try:
            assert peer.wait_for(OP_ACCEPTUPLOADREQ, 15), 'no upload slot was granted'
            time.sleep(1.1)  # past the one-second cache
            code, body, response = api.get('/uploads')
            assert code == 200 and body['count'] == 1 and body['truncated'] is False, body
            (item,) = body['uploads']
            assert set(item) == {'hash', 'name', 'upload_rate', 'session_uploaded', 'client'}, item
            assert item['hash'] == file_hash.hex() and item['name'] == 'shared.bin', item
            assert type(item['upload_rate']) is int and type(item['session_uploaded']) is int
            client = item['client']
            assert set(client) == {'id', 'name', 'software', 'address', 'port', 'country'}, client
            assert client['id'].isdigit() and client['name'] == 'identity-canary', client
            assert client['address'] == '127.0.0.2' and client['port'] > 0, client
            assert client['country'] == '' and isinstance(client['software'], str), client
            check_error(api.get('/uploads', token=False), 401)
            code, stats, _ = api.get('/stats')
            assert stats['active_uploads'] >= 1, stats
        finally:
            peer.close()
        wait_until(lambda: api.get('/uploads')[1]['count'] == 0, 'the uploader to leave', timeout=30,
                   interval=1.1)


def case_upload_country(binary, root):
    root.mkdir()
    for directory in ('Incoming', 'Temp'):
        (root / directory).mkdir()
    (root / 'Incoming' / 'shared.bin').write_bytes(bytes(range(256)) * 4096)
    database = root / 'geoip.mmdb'
    database.write_bytes(country_database())
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port, UDPEnable=0, FilterLanIPs=0,
               MaxUpload=0, Address='127.0.0.1', GeoIPEnabled=1, GeoIPAutoUpdate=0,
               GeoIPCacheTTLSeconds=3600, GeoIPCacheMaxEntries=500)
    with running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root)) as (proc, ec):
        wait_listening(rest_port, proc)
        api = Api(rest_port)
        file_hash = wait_shared(proc, ec, ['shared.bin'], 60)['shared.bin']
        peers = []
        try:
            for name in ('country-one', 'country-two'):
                peer = Peer('127.0.0.2', '127.0.0.1', peer_port, name, file_hash)
                peers.append(peer)
                assert peer.wait_for(OP_ACCEPTUPLOADREQ, 15), name
            time.sleep(1.1)
            body = api.get('/uploads')[1]
            if not body['geoip_source']:
                print('GeoIP unsupported by this build; enabled-country checks skipped')
                return
            assert len(body['uploads']) == 2, body
            ids = {item['client']['id'] for item in body['uploads']}
            assert len(ids) == 2, body
            assert all(item['client']['country'] == 'it' for item in body['uploads']), body
            # Modify this disposable, same-size fixture in place to expose result-cache hits.
            with database.open('r+b') as fixture:
                fixture.write(country_database('DE'))
            peers.pop().close()
            wait_until(lambda: api.get('/uploads')[1]['count'] == 1, 'one same-IP peer to leave',
                       interval=1.1)
            assert api.get('/uploads')[1]['uploads'][0]['client']['country'] == 'it'
            peers.pop().close()
            wait_until(lambda: api.get('/uploads')[1]['count'] == 0, 'last same-IP peer to leave',
                       interval=1.1)
            peer = Peer('127.0.0.2', '127.0.0.1', peer_port, 'country-new', file_hash)
            peers.append(peer)
            assert peer.wait_for(OP_ACCEPTUPLOADREQ, 15)
            time.sleep(1.1)
            body = api.get('/uploads')[1]
            assert body['uploads'][0]['client']['country'] == 'de', body
        finally:
            for peer in peers:
                peer.close()


def case_login(binary, root):
    root.mkdir()
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port, UDPEnable=0)
    with running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root)) as (proc, ec):
        wait_listening(rest_port, proc)
        api = Api(rest_port)

        # Concurrent logins: one verification runs at a time, the rest are told to retry.
        results = []

        def attempt():
            response, body = request(rest_port, 'POST', '/login', {'Authorization': basic(EC_PASSWORD)})
            results.append((response.status, response.getheader('Retry-After'), body))
        threads = [threading.Thread(target=attempt) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert len(results) == 6 and all(s in (200, 503) for s, _, _ in results), results
        assert any(s == 200 for s, _, _ in results)
        assert all(retry == '1' for s, retry, _ in results if s == 503), results

        # While a login is verified on its worker thread, the API and EC keep answering.
        stop = threading.Event()
        slow = []

        def hammer():
            while not stop.is_set():
                started = time.monotonic()
                request(rest_port, 'POST', '/login', {'Authorization': basic(EC_PASSWORD)})
                slow.append(time.monotonic() - started)
        worker = threading.Thread(target=hammer)
        worker.start()
        try:
            for _ in range(20):
                started = time.monotonic()
                assert api.get('/stats')[0] == 200
                assert ec.call(C['EC_OP_STAT_REQ'])[0] == C['EC_OP_STATS']
                assert time.monotonic() - started < 2
        finally:
            stop.set()
            worker.join(30)

        # An EC password change revokes every token at once, even for a cached endpoint.
        code, _, _ = api.get('/stats')
        other = Api(rest_port)
        assert code == 200 and other.get('/stats')[0] == 200
        full = tag(C['EC_TAG_DETAIL_LEVEL'], bytes([C['EC_DETAIL_FULL']]), 2)
        remote = tag(C['EC_TAG_PREFS_REMOTECTRL'], children=[
            tag(C['EC_TAG_EXTERNALCONN_PASSWD'], hashlib.md5(b'changed-password').digest(), 9)])
        assert ec.call(C['EC_OP_SET_PREFERENCES'], [full, remote])[0] == C['EC_OP_NOOP']
        for client in (api, other):
            check_error(client.get('/stats'), 401)
            check_error(client.get('/downloads'), 401)
            check_error(client.post('/search', {'q': 'x'}), 401)
        response, body = request(rest_port, 'POST', '/login', {'Authorization': basic(EC_PASSWORD)})
        assert response.status == 401, 'the old password still logs in'
        fresh = Api(rest_port, 'changed-password')
        assert fresh.get('/stats')[0] == 200 and fresh.get('/downloads')[0] == 200
        assert api.get('/stats')[0] == 401, 'a token issued before the change came back'


def run(binary):
    with tempfile.TemporaryDirectory(prefix='amule-rest-endpoints-') as temp:
        root = Path(temp)
        case_downloads(binary, root / 'downloads')
        case_search(binary, root / 'search')
        case_uploads(binary, root / 'uploads')
        case_upload_country(binary, root / 'upload-country')
        case_login(binary, root / 'login')
    print('REST API endpoint integration checks passed')


if __name__ == '__main__':
    retry_port_collisions(run, str(Path(sys.argv[1]).resolve()))
