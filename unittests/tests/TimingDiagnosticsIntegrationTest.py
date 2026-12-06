#!/usr/bin/env python3
# Copyright (c) 2026 aMule Team
# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify opt-in daemon timing without recording EC payloads."""
from pathlib import Path
import re
import sys
import tempfile
import time

from AllSearchIntegrationTest import C, EC, free_ports, retry_port_collisions, running_daemon, string, tag
from DaemonConfig import daemon_env, write_amule_conf
from ECWire import packet, read


def run_case(binary, root, enabled):
    root.mkdir()
    ec_port, peer_port = free_ports(2, peer_index=1)
    write_amule_conf(root, ec_port, Port=peer_port, UDPEnable=0, VerboseDebug=0)
    args = ('--disable-fatal', '--diagnostic-timing') if enabled else ('--disable-fatal',)
    with running_daemon(binary, root, (ec_port, peer_port), args=args, env=daemon_env(root)) as (_, ec):
        assert ec.call(C['EC_OP_STAT_REQ'])[0] == C['EC_OP_STATS']
        query = 'private-payload-sentinel'
        request = tag(C['EC_TAG_SEARCH_TYPE'], bytes([C['EC_SEARCH_KAD']]), 2,
                      [string(C['EC_TAG_SEARCH_NAME'], query),
                       string(C['EC_TAG_SEARCH_FILE_TYPE'], '')])
        assert ec.call(C['EC_OP_SEARCH_START'], [request])[0] == C['EC_OP_FAILED']
        cached = EC(ec_port, capabilities=[tag(C['EC_TAG_CAN_UTF8_NUMBERS']),
                                           tag(C['EC_TAG_CAN_LARGE_TAG_COUNT'])])
        try:
            detail = tag(C['EC_TAG_DETAIL_LEVEL'], bytes([C['EC_DETAIL_FULL']]), 2)
            for request_op, reply_op in (('EC_OP_GET_SHARED_FILES', 'EC_OP_SHARED_FILES'),
                                         ('EC_OP_GET_DLOAD_QUEUE', 'EC_OP_DLOAD_QUEUE')):
                cached.sock.sendall(packet(request_op, [detail]))
                assert read(cached.sock)[0] == C[reply_op]
        finally:
            cached.sock.close()
        local = EC(ec_port)
        try:
            local.sock.sock.sendall(packet('EC_OP_STAT_REQ', ()))
            assert local.sock.sock.recv(1) == b'', 'Protocol violation did not close the socket'
        finally:
            local.sock.close()
        ec.sock.close()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            log = (root / 'logfile').read_text(errors='replace')
            if 'External connection closed.' in log:
                break
            time.sleep(0.1)
        else:
            raise AssertionError('No connection-closed event')

    log = (root / 'logfile').read_text(errors='replace')
    timing = [line for line in log.splitlines() if '[timing]' in line]
    if not enabled:
        assert not timing, timing
        return
    assert timing, 'No diagnostic timing records'
    assert all(' DEBUG ' in line for line in timing), timing
    assert all(query not in line and 'regression' not in line for line in timing), timing
    for phase in ('init_common', 'preferences', 'known_files', 'client_credits', 'ip_filter', 'network_sockets',
                  'part_files', 'shared_scan'):
        assert any('startup.' + phase + ' elapsed_ms=' in line for line in timing), phase
    assert any(re.search(r'ec connection=\d+ accepted', line) for line in timing), timing
    for phase in ('key_exchange', 'srp_challenge', 'key_activation', 'srp_verify'):
        assert any('ec.handshake.' + phase in line and 'elapsed_ms=' in line for line in timing), phase
    starts = [re.search(r'ec connection=(\d+) request=(\d+) op=10 .* begin', line) for line in timing]
    starts = [match.groups() for match in starts if match]
    assert starts, timing
    connection, request = starts[0]
    key = f'ec connection={connection} request={request} op=10 reply=12 '
    assert any(key in line and re.search(r'processing_ms=\d+ prepared', line) for line in timing)
    assert any(key in line and re.search(r'send_call_ms=\d+', line) for line in timing)
    assert any(re.search(r'ec connection=\d+ request=\d+ op=38 reply=5 .*processing_ms=\d+ prepared', line)
               for line in timing)
    for request_op, reply_op in (('EC_OP_GET_SHARED_FILES', 'EC_OP_SHARED_FILES'),
                                 ('EC_OP_GET_DLOAD_QUEUE', 'EC_OP_DLOAD_QUEUE')):
        request_number, reply_number = C[request_op], C[reply_op]
        pattern = rf'ec connection=(\d+) request=(\d+) op={request_number} reply=-1 .*cached=1 .*prepared'
        matches = [re.search(pattern, line) for line in timing]
        matches = [match.groups() for match in matches if match]
        assert matches, (request_op, timing)
        connection, request = matches[0]
        key = f'ec connection={connection} request={request} op={request_number} reply={reply_number} '
        assert any(key in line and re.search(r'send_call_ms=\d+', line) for line in timing)
    assert any(re.search(r'ec connection=\d+ closed local=0 socket_error=\d+', line) for line in timing)
    assert any(re.search(r'ec connection=\d+ closed local=1 socket_error=\d+ reason=unencrypted_packet',
                         line) for line in timing)


def run(binary):
    with tempfile.TemporaryDirectory(prefix='amule-timing-test-') as temp:
        root = Path(temp)
        run_case(binary, root / 'off', False)
        run_case(binary, root / 'on', True)
    print('Daemon timing diagnostics integration checks passed')


if __name__ == '__main__':
    retry_port_collisions(run, str(Path(sys.argv[1]).resolve()))
