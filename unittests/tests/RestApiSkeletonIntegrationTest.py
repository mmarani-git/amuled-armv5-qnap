#!/usr/bin/env python3
# Copyright (c) 2026 aMule Team
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the opt-in REST API embedded in amuled: login, /stats, limits, shutdown."""
import base64
import hashlib
import http.client
import json
import re
import select
import socket
import sys
import tempfile
import time
from pathlib import Path

from AllSearchIntegrationTest import (C, free_ports, retry_port_collisions, running_daemon, spawn_daemon,
                                      stop_daemon)
from DaemonConfig import daemon_env, write_amule_conf

PASSWORD = 'rest-secret-pw-31337'
STATS_FIELDS = {
    'download_rate': int, 'upload_rate': int, 'session_downloaded': int, 'session_uploaded': int,
    'total_downloaded': int, 'total_uploaded': int, 'active_uploads': int,
    'downloading_sources': int, 'waiting_clients': int, 'kad_connected': bool,
}


def basic(password, user='anyone'):
    return 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()


def request(port, method, path, headers=None, body=None, conn=None):
    own = conn is None
    conn = conn or http.client.HTTPConnection('127.0.0.1', port, timeout=15)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        return response, data
    finally:
        if own:
            conn.close()


def login(port, password=PASSWORD, user='anyone'):
    return request(port, 'POST', '/login', {'Authorization': basic(password, user)})


def listening(port):
    try:
        socket.create_connection(('127.0.0.1', port), timeout=2).close()
        return True
    except OSError:
        return False


def wait_listening(port, proc):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        assert proc.poll() is None, 'daemon exited'
        if listening(port):
            return
        time.sleep(0.1)
    raise AssertionError('REST port never opened')


def raw(port, data, timeout=10):
    """Send raw bytes and return everything the server answers until it closes."""
    with socket.create_connection(('127.0.0.1', port), timeout=timeout) as sock:
        sock.sendall(data)
        out = b''
        try:
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                out += chunk
        except (ConnectionResetError, socket.timeout):
            pass
        return out


def write_conf(root, ec_port, peer_port, rest_port=None, ec_password=PASSWORD, **rest):
    keys = {'AcceptExternalConnections': 1, 'ECAddress': '127.0.0.1', 'ECPort': ec_port}
    if ec_password is not None:
        keys['ECPassword'] = hashlib.md5(ec_password.encode()).hexdigest()
    if rest_port is not None:
        keys.update(RestApiEnabled=1, RestApiAddress='127.0.0.1', RestApiPort=rest_port)
    keys.update(rest)
    write_amule_conf(root, ec_port, Port=peer_port, UDPEnable=0, VerboseDebug=0,
                     sections={'ExternalConnect': keys})


def case_disabled(binary, root):
    root.mkdir()
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    # RestApiPort is set but the feature is not enabled: nothing may listen.
    write_conf(root, ec_port, peer_port, RestApiPort=rest_port)
    with running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root), password=PASSWORD):
        assert not listening(rest_port), 'REST API listening although disabled'
    assert 'REST API' not in (root / 'logfile').read_text(errors='replace')


def case_empty_password(binary, root):
    # amuled itself exits without an EC password; the REST API must refuse before that.
    root.mkdir()
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port, ec_password=None)
    proc = spawn_daemon(binary, root, env=daemon_env(root))
    try:
        assert proc.wait(timeout=30) is not None
    finally:
        stop_daemon(proc, check=False)
    assert not listening(rest_port), 'REST API started without a password'
    log = (root / 'logfile').read_text(errors='replace')
    assert 'REST API not started' in log and 'password is empty' in log, log
    assert 'REST API listening' not in log


def case_bind_failure(binary, root):
    root.mkdir()
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port)
    with socket.socket() as blocker:
        blocker.bind(('127.0.0.1', rest_port))
        blocker.listen(1)
        with running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root),
                            password=PASSWORD) as (proc, ec):
            time.sleep(0.5)
            assert proc.poll() is None
            assert ec.call(C['EC_OP_STAT_REQ'])[0] == C['EC_OP_STATS']
        log = (root / 'logfile').read_text(errors='replace')
        assert 'REST API not started: cannot listen' in log, log


def check_stats(body):
    stats = json.loads(body)
    assert set(stats) == set(STATS_FIELDS), stats
    for key, kind in STATS_FIELDS.items():
        assert type(stats[key]) is kind, (key, stats[key])
        if kind is int:
            assert stats[key] >= 0, (key, stats[key])
    assert stats['total_downloaded'] >= stats['session_downloaded']
    assert stats['total_uploaded'] >= stats['session_uploaded']
    return stats


def case_enabled(binary, root):
    root.mkdir()
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port)
    keepalive = None
    tokens = []
    with running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root), password=PASSWORD,
                        stop_timeout=15) as (proc, ec):
        wait_listening(rest_port, proc)
        log = (root / 'logfile').read_text(errors='replace')
        assert f'REST API listening on 127.0.0.1:{rest_port}' in log, log

        # Login: Basic primary, JSON body alternative.
        response, body = login(rest_port)
        assert response.status == 200, body
        assert response.getheader('Cache-Control') == 'no-store'
        assert response.getheader('Content-Type') == 'application/json'
        reply = json.loads(body)
        assert set(reply) == {'token', 'expires_in'} and reply['expires_in'] == 3600, reply
        assert re.fullmatch('[0-9a-f]{64}', reply['token']), reply
        token = reply['token']
        tokens.append(token)
        response, body = request(rest_port, 'POST', '/login', {'Content-Type': 'application/json'},
                                 json.dumps({'password': PASSWORD}))
        assert response.status == 200, body
        other = json.loads(body)['token']
        assert other != token and re.fullmatch('[0-9a-f]{64}', other)
        tokens.append(other)
        # The MD5 digest EC clients already hold is accepted in either letter case.
        digest = hashlib.md5(PASSWORD.encode()).hexdigest()
        for text in (digest, digest.upper()):
            response, body = request(rest_port, 'POST', '/login', {'Content-Type': 'application/json'},
                                     json.dumps({'password_md5': text}))
            assert response.status == 200, body
            tokens.append(json.loads(body)['token'])

        # Unauthenticated and badly authenticated /stats.
        auth = {'Authorization': 'Bearer ' + token}
        for headers in ({}, {'Authorization': 'Bearer ' + '0' * 64}, {'Authorization': 'Bearer short'},
                        {'Authorization': basic(PASSWORD)}):
            response, body = request(rest_port, 'GET', '/stats', headers)
            assert response.status == 401, (headers, response.status)
            assert json.loads(body) == {'error': 'unauthorized'}

        # Authenticated /stats over one keep-alive connection, with ETag revalidation.
        conn = http.client.HTTPConnection('127.0.0.1', rest_port, timeout=15)
        for _ in range(5):
            response, body = request(rest_port, 'GET', '/stats', auth, conn=conn)
            assert response.status == 200, body
            assert response.getheader('Content-Type') == 'application/json'
            check_stats(body)
            etag = response.getheader('ETag')
            assert etag and etag.startswith('"'), etag
            response2, body2 = request(rest_port, 'GET', '/stats', dict(auth, **{'If-None-Match': etag}),
                                       conn=conn)
            if response2.status == 304:
                assert body2 == b'' and response2.getheader('ETag') == etag
                break
            assert response2.status == 200  # a rebuild landed between the two calls; try again
            time.sleep(1.1)
        else:
            raise AssertionError('never got a 304')
        conn.close()
        response, body = request(rest_port, 'GET', '/stats', dict(auth, **{'If-None-Match': '"nope"'}))
        assert response.status == 200
        assert ec.call(C['EC_OP_STAT_REQ'])[0] == C['EC_OP_STATS'], 'EC broke while REST in use'

        # Unknown path and wrong method.
        response, body = request(rest_port, 'GET', '/nope', auth)
        assert response.status == 404 and json.loads(body) == {'error': 'not found'}
        response, body = request(rest_port, 'GET', '/login', auth)
        assert response.status == 405 and response.getheader('Allow') == 'POST', response.status
        assert 'error' in json.loads(body)
        response, body = request(rest_port, 'POST', '/stats', auth, body='{}')
        assert response.status == 405 and response.getheader('Allow') == 'GET'

        # Size caps.
        out = raw(rest_port, b'GET /stats HTTP/1.1\r\nHost: x\r\nX-Pad: ' + b'a' * 9000 + b'\r\n\r\n')
        assert out.startswith(b'HTTP/1.1 431'), out[:60]
        out = raw(rest_port, b'POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: 20000\r\n\r\n')
        assert out.startswith(b'HTTP/1.1 413'), out[:60]
        out = raw(rest_port, b'POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\n\r\n{bad}')
        assert out.startswith(b'HTTP/1.1 400'), out[:60]

        # A stalled connection and a slow-trickle one are both closed near the 10 s read timeout.
        silent = socket.create_connection(('127.0.0.1', rest_port))
        trickle = socket.create_connection(('127.0.0.1', rest_port))
        start = time.monotonic()
        closed = {}
        pending = {silent: 'silent', trickle: 'trickle'}
        last_byte = 0
        while pending and time.monotonic() - start < 20:
            if time.monotonic() - last_byte >= 2 and 'trickle' not in closed:
                try:
                    trickle.sendall(b'G')
                except OSError:
                    pass
                last_byte = time.monotonic()
            ready, _, _ = select.select(list(pending), [], [], 0.5)
            for sock in ready:
                try:
                    data = sock.recv(1024)
                except OSError:
                    data = b''
                if not data or data.startswith(b'HTTP/1.1 408') or data.startswith(b'HTTP/1.1 400'):
                    closed[pending.pop(sock)] = time.monotonic() - start
        silent.close()
        trickle.close()
        assert set(closed) == {'silent', 'trickle'}, closed
        assert all(8 <= t <= 14 for t in closed.values()), closed

        # More than sixteen concurrent connections: the extra one is not served.
        held = []
        for _ in range(16):
            c = http.client.HTTPConnection('127.0.0.1', rest_port, timeout=15)
            response, body = request(rest_port, 'GET', '/stats', auth, conn=c)
            assert response.status == 200
            held.append(c)
        out = raw(rest_port, b'GET /stats HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer ' + token.encode() +
                  b'\r\n\r\n', timeout=5)
        assert out == b'', out[:60]
        held.pop().close()
        deadline = time.monotonic() + 5
        while True:
            out = raw(rest_port, b'GET /stats HTTP/1.1\r\nConnection: close\r\nAuthorization: Bearer ' +
                      token.encode() + b'\r\n\r\n', timeout=5)
            if out.startswith(b'HTTP/1.1 200'):
                break
            assert time.monotonic() < deadline, 'slot never freed'
            time.sleep(0.2)
        for c in held:
            c.close()

        # Token table holds at most eight tokens: older ones are evicted.
        for _ in range(9):
            response, body = login(rest_port)
            assert response.status == 200
            tokens.append(json.loads(body)['token'])
        valid = [t for t in tokens
                 if request(rest_port, 'GET', '/stats', {'Authorization': 'Bearer ' + t})[0].status == 200]
        assert len(valid) <= 8 and tokens[-1] in valid, len(valid)

        # Failed logins: identical bodies, then 429 once the per-address limit is reached.
        statuses, bodies = [], set()
        for attempt in range(8):
            response, body = login(rest_port, 'wrong-' + str(attempt), user='user%d' % attempt)
            statuses.append(response.status)
            if response.status == 401:
                bodies.add(body)
            else:
                assert response.status == 429, response.status
                assert int(response.getheader('Retry-After')) > 0
                assert response.getheader('Cache-Control') == 'no-store'
        assert statuses[:5] == [401] * 5 and set(statuses[5:]) == {429}, statuses
        assert len(bodies) == 1, bodies
        assert json.loads(bodies.pop()) == {'error': 'invalid credentials'}
        # While locked out even the right password is refused.
        assert login(rest_port)[0].status == 429
        assert ec.call(C['EC_OP_STAT_REQ'])[0] == C['EC_OP_STATS'], 'EC broke after REST use'

        # Graceful shutdown with a keep-alive connection still open.
        keepalive = http.client.HTTPConnection('127.0.0.1', rest_port, timeout=15)
        response, body = request(rest_port, 'GET', '/stats', {'Authorization': 'Bearer ' + tokens[-1]},
                                 conn=keepalive)
        assert response.status == 200
        started = time.monotonic()
        proc.terminate()
        assert proc.wait(timeout=15) == 0, 'daemon did not exit cleanly'
        print(f'shutdown with open keep-alive connection took {time.monotonic() - started:.2f} s')
    try:
        assert keepalive.sock is None or keepalive.sock.recv(1) == b''
    except (ConnectionResetError, OSError):
        pass
    assert not listening(rest_port)
    text = ''.join(p.read_text(errors='replace') for p in root.iterdir()
                   if p.is_file() and p.name in ('logfile', 'console.log'))
    secrets = [PASSWORD, hashlib.md5(PASSWORD.encode()).hexdigest(), basic(PASSWORD).split()[1]] + tokens
    for secret in secrets:
        assert secret not in text, 'secret leaked to log'
    assert 'Bearer' not in text


def run(binary):
    with tempfile.TemporaryDirectory(prefix='amule-rest-test-') as temp:
        root = Path(temp)
        case_disabled(binary, root / 'off')
        case_empty_password(binary, root / 'nopw')
        case_bind_failure(binary, root / 'bindfail')
        case_enabled(binary, root / 'on')
    print('REST API skeleton integration checks passed')


if __name__ == '__main__':
    retry_port_collisions(run, str(Path(sys.argv[1]).resolve()))
