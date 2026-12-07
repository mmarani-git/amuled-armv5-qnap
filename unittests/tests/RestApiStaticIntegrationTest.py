#!/usr/bin/env python3
# Copyright (c) 2026 aMule Team
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the static web UI served by the REST API of amuled: embedded assets and RestApiWebRoot."""
import gzip
import http.client
import re
import socket
import sys
import tempfile
import time
from html.parser import HTMLParser
from pathlib import Path

from AllSearchIntegrationTest import free_ports, retry_port_collisions, running_daemon
from DaemonConfig import daemon_env
from RestApiSkeletonIntegrationTest import PASSWORD, raw, request, wait_listening, write_conf

WEBUI = Path(__file__).resolve().parents[2] / 'webui'
FLAGS = WEBUI.parent / 'src' / 'icons' / 'flags'
SECURITY = {
    'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' "
                               "data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors 'none'",
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
    'Cross-Origin-Opener-Policy': 'same-origin',
    'X-Frame-Options': 'DENY',
    'Permissions-Policy': 'interest-cohort=()',
}
TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
         '.css': 'text/css; charset=utf-8'}


def web_files():
    return sorted(p for p in WEBUI.rglob('*') if p.is_file())


def route(path):
    rel = path.relative_to(WEBUI).as_posix()
    return '/' if rel == 'index.html' else '/ui/' + rel


def check_security(response):
    for name, value in SECURITY.items():
        assert response.getheader(name) == value, (name, response.getheader(name))
    assert response.getheader('Cache-Control') in ('no-cache', 'no-store'), response.getheader('Cache-Control')


class IndexParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs, self.problems = [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'script' and 'src' not in attrs:
            self.problems.append('inline script')
        if tag == 'style':
            self.problems.append('inline style')
        if 'style' in attrs:
            self.problems.append('style attribute')
        if any(name.startswith('on') for name in attrs):
            self.problems.append('event handler attribute')
        for name in ('src', 'href'):
            if name in attrs and tag != 'a':
                self.refs.append(attrs[name])

    def handle_data(self, data):
        pass


def check_embedded_files(port):
    for path in web_files():
        url = route(path)
        original = path.read_bytes()
        expected_type = TYPES.get(path.suffix)

        # gzip variant
        response, body = request(port, 'GET', url, {'Accept-Encoding': 'gzip'})
        assert response.status == 200, (url, response.status)
        assert response.getheader('Content-Encoding') == 'gzip', url
        assert response.getheader('Vary') == 'Accept-Encoding'
        assert gzip.decompress(body) == original, f'{url} differs from webui/'
        if expected_type:
            assert response.getheader('Content-Type') == expected_type, response.getheader('Content-Type')
        check_security(response)
        assert response.getheader('Cache-Control') == 'no-cache'
        gz_tag = response.getheader('ETag')
        assert re.fullmatch(r'"[0-9a-f]{16}-gzip"', gz_tag), gz_tag
        assert int(response.getheader('Content-Length')) == len(body)

        # identity variant: inflated by the daemon
        response, body = request(port, 'GET', url, {'Accept-Encoding': 'identity'})
        assert response.status == 200 and body == original, url
        assert response.getheader('Content-Encoding') is None
        assert response.getheader('Vary') == 'Accept-Encoding'
        id_tag = response.getheader('ETag')
        assert re.fullmatch(r'"[0-9a-f]{16}"', id_tag) and id_tag != gz_tag, id_tag
        check_security(response)
        response, body = request(port, 'GET', url)
        assert response.status == 200 and body == original, 'no Accept-Encoding means identity'
        response, body = request(port, 'GET', url, {'Accept-Encoding': 'gzip;q=0, br'})
        assert response.status == 200 and body == original and response.getheader('Content-Encoding') is None
        response, body = request(port, 'GET', url, {'Accept-Encoding': 'deflate, *'})
        assert response.getheader('Content-Encoding') == 'gzip' and gzip.decompress(body) == original

        # revalidation: a tag only matches the representation it belongs to
        for headers, tag in (({'Accept-Encoding': 'gzip'}, gz_tag), ({}, id_tag)):
            response, body = request(port, 'GET', url, dict(headers, **{'If-None-Match': tag}))
            assert response.status == 304 and body == b'', (url, response.status)
            assert response.getheader('ETag') == tag
            check_security(response)
        response, body = request(port, 'GET', url, {'Accept-Encoding': 'gzip', 'If-None-Match': id_tag})
        assert response.status == 200, 'identity tag must not validate the gzip representation'
        response, body = request(port, 'GET', url, {'If-None-Match': '"nope", ' + id_tag})
        assert response.status == 304

        # HEAD: same headers, no body
        response, body = request(port, 'HEAD', url, {'Accept-Encoding': 'gzip'})
        assert response.status == 200 and body == b''
        assert response.getheader('ETag') == gz_tag and response.getheader('Content-Encoding') == 'gzip'
        assert int(response.getheader('Content-Length')) > 0
        check_security(response)
    index = (WEBUI / 'index.html').read_bytes()
    response, body = request(port, 'GET', '/index.html')
    assert response.status == 200 and body == index


def check_flags(port):
    sources = sorted(FLAGS.glob('*.png'))
    assert len(sources) == 759
    for path in sources:
        url = '/ui/flags/' + path.name.replace('@', '-')
        original = path.read_bytes()
        response, body = request(port, 'GET', url, {'Accept-Encoding': 'gzip'})
        assert response.status == 200, (url, response.status)
        assert response.getheader('Content-Type') == 'image/png', url
        assert response.getheader('Content-Encoding') == 'gzip', url
        assert gzip.decompress(body) == original, url
        check_security(response)
        gz_tag = response.getheader('ETag')
        response, body = request(port, 'GET', url)
        assert response.status == 200 and body == original, url
        assert response.getheader('Content-Encoding') is None
        id_tag = response.getheader('ETag')
        assert re.fullmatch(r'"[0-9a-f]{16}"', id_tag), (url, id_tag)
        assert gz_tag == id_tag[:-1] + '-gzip"'
        if path.stem in ('it', 'it@2x', 'it@3x', 'unknown', 'unknown@2x', 'unknown@3x'):
            for encoding, tag in (('identity', id_tag), ('gzip', gz_tag)):
                response, body = request(port, 'GET', url, {
                    'Accept-Encoding': encoding, 'If-None-Match': tag})
                assert response.status == 304 and body == b'', url
                check_security(response)
                response, body = request(port, 'HEAD', url, {'Accept-Encoding': encoding})
                assert response.status == 200 and body == b'', url
                assert response.getheader('ETag') == tag
                assert int(response.getheader('Content-Length')) > 0
    for name in ('it@2x.png', 'it%402x.png', 'it-4x.png', 'IT.png', 'zz.png',
                 'it.svg', 'invented.png', 'it-2x.png/extra', '../flags/it.png'):
        out = raw(port, (f'GET /ui/flags/{name} HTTP/1.1\r\nHost: x\r\n'
                         'Connection: close\r\n\r\n').encode())
        assert out.split(b' ', 2)[1] in (b'400', b'404'), (name, out[:80])


def check_index_is_clean():
    parser = IndexParser()
    parser.feed((WEBUI / 'index.html').read_text())
    assert not parser.problems, parser.problems
    assert parser.refs, 'index.html references no assets'
    for ref in parser.refs:
        assert ref.startswith('/ui/'), ref
        assert (WEBUI / ref[len('/ui/'):]).is_file(), ref


def check_errors(port):
    for method in ('POST', 'PUT', 'DELETE', 'PATCH'):
        for url in ('/', '/index.html', '/ui/app.js', '/ui/nothing.js'):
            response, body = request(port, method, url, {'Content-Length': '0'} if method != 'POST' else {},
                                     body=b'' if method == 'POST' else None)
            assert response.status == 405, (method, url, response.status)
            assert response.getheader('Allow') == 'GET, HEAD'
            check_security(response)
    response, body = request(port, 'GET', '/ui/nothing.js')
    assert response.status == 404 and b'"error"' in body
    assert response.getheader('Content-Type') == 'application/json'
    check_security(response)
    response, body = request(port, 'HEAD', '/ui/nothing.js')
    assert response.status == 404 and body == b''
    for url in ('/ui/', '/ui', '/ui/index.html', '/ui/views/', '/index.html/', '/ui/app.js/', '/ui//app.js',
                '/ui/../index.html', '/ui/./app.js', '/ui/%2e%2e/index.html', '/ui/%2E%2E%2Fapp.js',
                '/ui/..%2fapp.js', '/ui/app.js%00', '/ui/app.js%00.css', '/ui/%61pp.js', '/ui/app%2ejs',
                '/ui/..%5capp.js', '/ui/..\\app.js', '/ui/app.js\\', '/ui/caf\u00e9.js'.encode('utf-8'),
                '/ui/etc/passwd', '/ui/....//app.js', '/ui/app.js?x=../..', '/ui/.',
                '/ui/%2fetc%2fpasswd', '/ui/APP.JS'):
        target = url
        if isinstance(url, bytes):
            data = b'GET ' + url + b' HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n'
        else:
            data = f'GET {url} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n'.encode('latin-1')
        out = raw(port, data)
        status = out.split(b' ', 2)[1]
        if url == '/ui/app.js?x=../..':
            assert status == b'200', (url, out[:80])  # the query string is not part of the path
        else:
            assert status in (b'404', b'400'), (target, out[:80])
    # a NUL or a control byte inside the target
    for byte in (b'\x00', b'\x01', b'\x7f', b'\xff'):
        out = raw(port, b'GET /ui/app' + byte + b'.js HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n')
        assert out == b'' or out.split(b' ', 2)[1] in (b'404', b'400'), (byte, out[:80])
    # Static paths do not need a token but the API still does.
    response, body = request(port, 'GET', '/stats')
    assert response.status == 401
    assert response.getheader('X-Content-Type-Options') == 'nosniff'
    assert response.getheader('Cache-Control') == 'no-store'
    # Static requests count toward the per-connection limit (100 requests).
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
    for i in range(100):
        response, body = request(port, 'GET', '/ui/style.css', {'If-None-Match': '*'}, conn=conn)
        assert response.status == 304, (i, response.status)
    assert response.getheader('Connection') == 'close'
    conn.close()
    # Static requests never hit the login limiter: many of them, then a login still works.
    for _ in range(10):
        assert request(port, 'GET', '/')[0].status == 200


def check_connection_cap(port):
    held = []
    for _ in range(16):
        c = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
        response, body = request(port, 'GET', '/ui/style.css', conn=c)
        assert response.status == 200
        held.append(c)
    out = raw(port, b'GET /ui/style.css HTTP/1.1\r\nHost: x\r\n\r\n', timeout=5)
    assert out == b'', out[:60]
    for c in held:
        c.close()
    deadline = time.monotonic() + 5
    while not request(port, 'GET', '/ui/style.css')[0].status == 200:
        assert time.monotonic() < deadline
        time.sleep(0.2)


def rss_kib(pid):
    for line in Path(f'/proc/{pid}/status').read_text().splitlines():
        if line.startswith('VmRSS:'):
            return int(line.split()[1])
    raise AssertionError('no VmRSS')


def case_embedded(binary, root):
    root.mkdir()
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port)
    with running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root), password=PASSWORD,
                        stop_timeout=15) as (proc, ec):
        wait_listening(rest_port, proc)
        log = (root / 'logfile').read_text(errors='replace')
        assert re.search(r'REST API serves the embedded web UI \(\d+ files, version [0-9a-f]{16}\)', log), log
        check_index_is_clean()
        check_embedded_files(rest_port)
        check_flags(rest_port)
        check_errors(rest_port)
        check_connection_cap(rest_port)
        print(f'idle RSS with REST API and embedded assets: {rss_kib(proc.pid)} KiB')


def case_dev_override(binary, root):
    root.mkdir()
    web = root / 'web'
    (web / 'views').mkdir(parents=True)
    (web / 'index.html').write_text('<!DOCTYPE html><title>dev</title>')
    (web / 'app.js').write_text('// dev app\n')
    (web / 'views' / 'extra.js').write_text('// extra\n')
    (web / 'flags').mkdir()
    (web / 'flags' / 'it.png').write_text('must not override embedded artwork')
    (web / 'flags' / 'invented.png').write_text('not in the embedded inventory')
    (web / 'big.js').write_bytes(b'x' * (256 * 1024 + 1))
    (web / 'ok.js').write_bytes(b'y' * (256 * 1024))
    outside = root / 'outside'
    outside.mkdir()
    (outside / 'secret.txt').write_text('secret')
    (web / 'link.txt').symlink_to(outside / 'secret.txt')
    (web / 'dirlink').symlink_to(outside)
    (web / 'inside-link.js').symlink_to(web / 'app.js')
    (web / 'dir.js').mkdir()
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root, ec_port, peer_port, rest_port, RestApiWebRoot=str(web))
    with running_daemon(binary, root, (ec_port, peer_port), env=daemon_env(root), password=PASSWORD,
                        stop_timeout=15) as (proc, ec):
        wait_listening(rest_port, proc)
        log = (root / 'logfile').read_text(errors='replace')
        assert 'WARNING: the REST API serves the web UI from the directory' in log, log
        check_flags(rest_port)
        response, body = request(rest_port, 'GET', '/ui/app.js', {'Accept-Encoding': 'gzip'})
        assert response.status == 200 and body == b'// dev app\n'
        assert response.getheader('Content-Type') == 'text/javascript; charset=utf-8'
        check_security(response)
        tag = response.getheader('ETag')
        (web / 'app.js').write_text('// changed\n')
        response, body = request(rest_port, 'GET', '/ui/app.js', {'If-None-Match': tag})
        assert response.status == 200 and body == b'// changed\n' and response.getheader('ETag') != tag
        response, body = request(rest_port, 'GET', '/')
        assert response.status == 200 and b'<title>dev</title>' in body
        assert request(rest_port, 'GET', '/ui/views/extra.js')[1] == b'// extra\n'
        assert request(rest_port, 'GET', '/ui/inside-link.js')[1] == b'// changed\n'
        assert request(rest_port, 'GET', '/ui/ok.js')[0].status == 200
        for url in ('/ui/big.js', '/ui/link.txt', '/ui/dirlink/secret.txt', '/ui/dir.js', '/ui/views',
                    '/ui/style.css', '/ui/%2e%2e/outside/secret.txt', '/ui/../outside/secret.txt'):
            response, body = request(rest_port, 'GET', url)
            assert response.status == 404 and b'secret' not in body, (url, response.status)
        out = raw(rest_port, b'GET /ui/../outside/secret.txt HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n')
        assert out.split(b' ', 2)[1] == b'404' and b'secret' not in out
    # A webroot that is not a directory falls back to the embedded UI.
    root2 = root / 'fallback'
    root2.mkdir()
    ec_port, peer_port, rest_port = free_ports(3, peer_index=1)
    write_conf(root2, ec_port, peer_port, rest_port, RestApiWebRoot=str(root / 'missing'))
    with running_daemon(binary, root2, (ec_port, peer_port), env=daemon_env(root2), password=PASSWORD,
                        stop_timeout=15) as (proc, ec):
        wait_listening(rest_port, proc)
        assert request(rest_port, 'GET', '/ui/app.js')[1] == (WEBUI / 'app.js').read_bytes()
        assert 'is not a usable directory' in (root2 / 'logfile').read_text(errors='replace')


def run(binary):
    with tempfile.TemporaryDirectory(prefix='amule-rest-static-', dir=Path.cwd()) as temp:
        root = Path(temp)
        case_embedded(binary, root / 'embedded')
        case_dev_override(binary, root / 'dev')
    print('REST API static web UI integration checks passed')


if __name__ == '__main__':
    retry_port_collisions(run, str(Path(sys.argv[1]).resolve()))
