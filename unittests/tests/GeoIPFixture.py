#!/usr/bin/env python3
# Copyright (c) 2026 aMule Team
# SPDX-License-Identifier: GPL-2.0-or-later
"""Self-contained test MMDB; like MaxMindDBUpdateTest, every IPv4 resolves to one country."""


def country_database(country='IT'):
    def string(value):
        data = value.encode('ascii')
        assert len(data) < 29
        return bytes([0x40 + len(data)]) + data

    assert len(country) == 2 and country.isascii() and country.isalpha()
    data = b'\0\0\x11\0\0\x11' + b'\0' * 16
    data += b'\xe1' + string('country') + b'\xe1' + string('iso_code') + string(country)
    data += b'\xab\xcd\xefMaxMind.com\xe9'
    for key, value in (
        ('node_count', b'\xc1\x01'),
        ('record_size', b'\xa1\x18'),
        ('ip_version', b'\xa1\x04'),
        ('database_type', string('Test-Country')),
        ('languages', b'\x01\x04' + string('en')),
        ('binary_format_major_version', b'\xa1\x02'),
        ('binary_format_minor_version', b'\xa1\0'),
        ('build_epoch', b'\x01\x02\x01'),
        ('description', b'\xe1' + string('en') + string('Country cache test')),
    ):
        data += string(key) + value
    return data
