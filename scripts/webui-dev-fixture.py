#!/usr/bin/env python3
# Copyright (c) 2026 aMule Team
# SPDX-License-Identifier: GPL-2.0-or-later
"""An isolated amuled for developing and testing the web UI. Loopback only; no outside network.

  python3 scripts/webui-dev-fixture.py [--rest-port 14714] [--root DIR] [--no-podman BINARY]

It starts the native amuled of the build tree inside the build-host container (podman,
`--network host`, only loopback addresses are used) with:

  * the REST API on 127.0.0.1:14714 (EC on 14712, eD2k peer port 14713, UDP 14715),
  * the EC / web UI password `regression` (open http://127.0.0.1:14714/ and log in with it),
  * RestApiWebRoot pointing at the repo's webui/ directory, so editing the files shows after a
    browser reload without rebuilding the daemon,
  * three part files in the download queue (one half done, one paused, one with a very long
    name), one shared file with a loopback peer holding an upload slot, and a loopback eD2k
    server answering every search with 120 results, so `local` and `global` searches work.
    Kad is off: a Kad search answers 409 ("Kad is not running"), which exercises that message.

The daemon state lives in --root (default ~/amuled-ts212-build/webui-fixture) and is rebuilt
when the fixture starts. Commands on stdin while it runs: `stop` (kill the daemon, to see the
offline banner), `start` (start it again), `quit`. Ctrl-C also quits. A READY line is printed
once it is usable.

Options: --tree (native build tree), --image (build-host image), --no-podman BINARY (run a
binary that runs on this host directly instead of through podman), --embedded (leave out
RestApiWebRoot to test the UI compiled into the binary).
"""
import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'unittests' / 'tests'))

from AllSearchIntegrationTest import C, connect_daemon, exact, log_snapshot, tag  # noqa: E402
from CancelCompletedIntegrationTest import part_met  # noqa: E402
from DaemonConfig import EC_PASSWORD, write_amule_conf  # noqa: E402
from RestApiSkeletonIntegrationTest import basic, request, wait_listening  # noqa: E402
from ShareWatcherMoveIntegrationTest import shared  # noqa: E402
from UploadSlotScopeIntegrationTest import OP_ACCEPTUPLOADREQ, Peer  # noqa: E402

RESULT_COUNT = 120
NAMES = ['Ubuntu 24.04 desktop amd64.iso', 'Debian netinst.iso', 'Public domain audiobook - chapter %d.mp3',
         'Holiday photos 2025 part %d.zip', 'Open source conference talk %d.mkv',
         'Free sheet music collection %d.pdf']
LONG_NAME = 'A very long file name that keeps going and going ' + 'so that the user interface has to cut it ' * 4 + '.bin'
WEBROOT = '/webui'


def record(i):
    template = NAMES[i % len(NAMES)]
    name = (template % i if '%d' in template else f'{template} ({i})').encode()
    if i == 7:
        name = LONG_NAME.encode()
    elif i == 8:
        name = 'Caf\u00e9 <b>bold</b> & "quotes" \u65e5\u672c\u8a9e.txt'.encode()
    size = 700_000 + i * 37_000_000 % 3_900_000_000
    tags = (b'\x02\x01\x00\x01' + struct.pack('<H', len(name)) + name
            + b'\x03\x01\x00\x02' + struct.pack('<I', size)
            + b'\x03\x01\x00\x15' + struct.pack('<I', 1 + i % 9)
            + b'\x03\x01\x00\x30' + struct.pack('<I', i % 4))
    return hashlib.md5(b'webui-result-%d' % i).digest() + struct.pack('<IHI', 0, 0, 4) + tags


class Ed2kServer:
    """A loopback eD2k server: accepts logins (again after a reconnect) and answers every search."""

    def __init__(self):
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(4)
        self.port = self.listener.getsockname()[1]
        self.results = [record(i) for i in range(RESULT_COUNT)]
        threading.Thread(target=self.accept_loop, daemon=True).start()

    def accept_loop(self):
        while True:
            try:
                peer, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(peer,), daemon=True).start()

    def serve(self, peer):
        try:
            with peer:
                while True:
                    _, length = struct.unpack('<BI', exact(peer, 5))
                    packet = exact(peer, length)
                    if packet[0] == 1:  # OP_LOGINREQUEST
                        body = b'\x40' + struct.pack('<II', 0x12345678, 0)
                        peer.sendall(struct.pack('<BI', 0xe3, len(body)) + body)
                    elif packet[0] == 0x16:  # OP_SEARCHREQUEST
                        body = b'\x33' + struct.pack('<I', len(self.results)) + b''.join(self.results)
                        peer.sendall(struct.pack('<BI', 0xe3, len(body)) + body)
        except (EOFError, OSError):
            pass

    def close(self):
        self.listener.close()


class Fixture:
    def __init__(self, args):
        self.args = args
        self.root = Path(args.root).resolve()
        self.rest = args.rest_port
        self.ec_port, self.peer_port, self.udp_port = self.rest - 2, self.rest - 1, self.rest + 1
        self.proc = self.ec = self.server = self.peer = None
        self.name = f'amuled-webui-fixture-{self.rest}'
        self.paused_hash = bytes(range(32, 48)).hex()

    def prepare(self):
        if self.root.exists():
            shutil.rmtree(self.root)
        for d in ('Incoming', 'Temp'):
            (self.root / d).mkdir(parents=True)
        if self.args.geoip_country:
            from GeoIPFixture import country_database
            (self.root / 'geoip.mmdb').write_bytes(country_database(self.args.geoip_country))
        webroot = None if self.args.embedded else str(REPO / 'webui') if self.args.no_podman else WEBROOT
        write_amule_conf(
            self.root, self.ec_port, Port=self.peer_port, UDPPort=self.udp_port, ConnectToKad=0,
            ConnectToED2K=1, FilterLanIPs=0, MaxUpload=0,
            GeoIPEnabled=int(bool(self.args.geoip_country)), GeoIPAutoUpdate=0,
            sections={'ExternalConnect': {
                'AcceptExternalConnections': 1, 'ECAddress': '127.0.0.1', 'ECPort': self.ec_port,
                'ECPassword': hashlib.md5(EC_PASSWORD.encode()).hexdigest(),
                'RestApiEnabled': 1, 'RestApiAddress': '127.0.0.1', 'RestApiPort': self.rest,
                'RestApiWebRoot': webroot}})
        (self.root / 'Incoming' / 'shared-sample.bin').write_bytes(bytes(range(256)) * 4096)
        parts = [
            ('002', bytes(range(16, 32)), 'half-done-sample.iso', 4 << 20, 2 << 20),
            ('003', bytes(range(32, 48)), 'just-started-sample.mkv', 700 << 20, 0),
            ('004', bytes(range(48, 64)), LONG_NAME, 3 << 20, 0),
        ]
        for number, file_hash, name, size, done in parts:
            (self.root / f'Temp/{number}.part').write_bytes(b'\0' * done)
            (self.root / f'Temp/{number}.part.met').write_bytes(part_met(file_hash, name, size, [(done, size)]))

    def command(self):
        if self.args.no_podman:
            return [self.args.no_podman, '-c', str(self.root), '--disable-fatal']
        return ['podman', 'run', '--rm', '--network', 'host', '--name', self.name,
                '-e', f'HOME={self.root}', '-e', 'LC_ALL=C.UTF-8',
                '-v', f'{self.root}:{self.root}', '-v', f'{REPO / "webui"}:{WEBROOT}:ro',
                '-v', f'{self.args.tree}:/build:ro', self.args.image,
                '/build/src/amuled', '-c', str(self.root), '--disable-fatal']

    def start(self):
        self.server = Ed2kServer()
        snapshot = log_snapshot(self.root / 'logfile')
        with (self.root / 'console.log').open('a') as console:
            self.proc = subprocess.Popen(self.command(), stdout=console, stderr=subprocess.STDOUT,
                                         env=dict(os.environ, LC_ALL='C.UTF-8'))
        self.ec = connect_daemon(self.proc, self.ec_port, self.root, self.peer_port, self.udp_port,
                                 True, snapshot)
        wait_listening(self.rest, self.proc)
        assert self.ec.call(C['EC_OP_SERVER_ADD'], [tag(C['EC_TAG_SERVER_ADDRESS'],
                            f'localhost:{self.server.port}'.encode() + b'\0', 6)])[0] == C['EC_OP_NOOP']
        assert self.ec.call(C['EC_OP_SERVER_CONNECT'])[0] == C['EC_OP_NOOP']
        token = self.login()
        for _ in range(60):
            if self.api(token, 'GET', '/downloads')['total'] >= 3:
                break
            time.sleep(0.5)
        self.api(token, 'POST', f'/downloads/{self.paused_hash}/pause')
        self.start_peer()

    def login(self):
        response, body = request(self.rest, 'POST', '/login', {'Authorization': basic(EC_PASSWORD)})
        assert response.status == 200, body
        return json.loads(body)['token']

    def api(self, token, method, path):
        _, body = request(self.rest, method, path, {'Authorization': 'Bearer ' + token})
        return json.loads(body)

    def start_peer(self):
        file_hash = None
        for _ in range(120):
            file_hash = shared(self.ec).get('shared-sample.bin')
            if file_hash:
                break
            time.sleep(0.5)
        if file_hash is None:
            print('warning: the sample file was never shared; no upload peer', file=sys.stderr)
            return
        self.peer = Peer('127.0.0.2', '127.0.0.1', self.peer_port, 'sample-peer', file_hash)
        if not self.peer.wait_for(OP_ACCEPTUPLOADREQ, 20):
            print('warning: the sample peer got no upload slot', file=sys.stderr)

    def stop(self):
        if self.peer:
            self.peer.close()
            self.peer = None
        if self.ec:
            self.ec.sock.close()
            self.ec = None
        if self.proc and self.proc.poll() is None:
            if self.args.no_podman:
                self.proc.terminate()
            else:
                subprocess.run(['podman', 'stop', '-t', '5', self.name], capture_output=True)
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        if self.server:
            self.server.close()
            self.server = None


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    parser.add_argument('--rest-port', type=int, default=14714)
    parser.add_argument('--root', default=str(Path.home() / 'amuled-ts212-build' / 'webui-fixture'))
    parser.add_argument('--tree', default=str(Path.home() / 'amuled-ts212-build' / 'native-trixie-v2'))
    parser.add_argument('--image', default='localhost/amuled-ts212-buildhost')
    parser.add_argument('--no-podman', metavar='BINARY')
    parser.add_argument('--embedded', action='store_true',
                        help='serve the UI embedded in the binary instead of RestApiWebRoot')
    parser.add_argument('--geoip-country', choices=('IT', 'DE', 'US'),
                        help='install a synthetic test MMDB resolving every IPv4 to this country')
    args = parser.parse_args()
    fixture = Fixture(args)

    def on_term(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_term)
    try:
        fixture.prepare()
        fixture.start()
        print(f'READY http://127.0.0.1:{fixture.rest}/ (commands: stop, start, quit)',
              flush=True)
        for line in sys.stdin:
            command = line.strip()
            if command == 'stop':
                fixture.stop()
                print('STOPPED', flush=True)
            elif command == 'start':
                fixture.stop()
                fixture.start()
                print('READY', flush=True)
            elif command == 'quit':
                break
        else:
            while True:  # stdin closed: keep serving until killed
                time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        fixture.stop()


if __name__ == '__main__':
    main()
