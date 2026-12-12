import assert from 'node:assert/strict';
import test from 'node:test';

import {
	formatBytes, formatEta, formatPercent, formatRate, formatRatio, formatSeconds, formatSize2, formatUtc, humanStatus, parseCount, parseSize, percent,
} from '../../webui/format.js';

test('formatBytes uses binary units and sensible precision', () => {
	assert.equal(formatBytes(0), '0 B');
	assert.equal(formatBytes(1023), '1023 B');
	assert.equal(formatBytes(1024), '1.00 KiB');
	assert.equal(formatBytes(1536), '1.50 KiB');
	assert.equal(formatBytes(10 * 1024), '10.0 KiB');
	assert.equal(formatBytes(150 * 1024), '150 KiB');
	assert.equal(formatBytes(5 * 1024 ** 3), '5.00 GiB');
	assert.equal(formatBytes(2 ** 50), '1.00 PiB');
	assert.equal(formatBytes(2 ** 60), '1024 PiB');
});

test('formatBytes and formatRate reject bad input', () => {
	for (const bad of [-1, NaN, Infinity, null, undefined, '5']) {
		assert.equal(formatBytes(bad), '–');
		assert.equal(formatRate(bad), '–');
	}
	assert.equal(formatRate(2048), '2.00 KiB/s');
});

test('percent clamps and keeps one decimal', () => {
	assert.equal(percent(0, 100), 0);
	assert.equal(percent(50, 100), 50);
	assert.equal(percent(1, 3), 33.3);
	assert.equal(percent(999, 1000), 99.9);
	assert.equal(percent(2000, 1000), 100);
	assert.equal(percent(5, 0), 0);
	assert.equal(percent(-5, 10), 0);
	assert.equal(formatPercent(50), '50%');
	assert.equal(formatPercent(33.3), '33.3%');
});

test('parseSize converts units and validates', () => {
	assert.deepEqual(parseSize('', 'MB'), { empty: true });
	assert.deepEqual(parseSize('  ', 'MB'), { empty: true });
	assert.deepEqual(parseSize('1', 'KB'), { bytes: 1024 });
	assert.deepEqual(parseSize('1.5', 'MB'), { bytes: 1572864 });
	assert.deepEqual(parseSize(' 2 ', 'GB'), { bytes: 2 * 1024 ** 3 });
	assert.deepEqual(parseSize('.5', 'KB'), { bytes: 512 });
	assert.deepEqual(parseSize('0', 'KB'), { bytes: 0 });
	for (const bad of ['-1', '1e3', '1,5', 'abc', '0x10', '1 2']) {
		assert.ok(parseSize(bad, 'MB').error, bad);
	}
	assert.ok(parseSize('1', 'TB').error);
	assert.ok(parseSize('9'.repeat(30), 'GB').error);
});

test('parseCount accepts whole numbers only', () => {
	assert.deepEqual(parseCount(''), { empty: true });
	assert.deepEqual(parseCount('0'), { value: 0 });
	assert.deepEqual(parseCount(' 12 '), { value: 12 });
	for (const bad of ['-1', '1.5', 'x', '1234567890']) {
		assert.ok(parseCount(bad).error, bad);
	}
});

test('small helpers', () => {
	assert.equal(formatSeconds(0), '0 s');
	assert.equal(formatSeconds(59.2), '1 min 0 s');
	assert.equal(formatSeconds(75), '1 min 15 s');
	assert.equal(humanStatus('insufficient_space'), 'insufficient space');
	assert.equal(humanStatus(undefined), 'unknown');
});

test('formatEta follows amulegui duration thresholds', () => {
	assert.equal(formatEta(null), 'Unknown');
	assert.equal(formatEta(0), '00 s');
	assert.equal(formatEta(59), '59 s');
	assert.equal(formatEta(61), '1:01 min');
	assert.equal(formatEta(3599), '59:59 min');
	assert.equal(formatEta(3600), '1:00 h');
	assert.equal(formatEta(86399), '23:59 h');
	assert.equal(formatEta(86400), '1 d 00:00 h');
});

test('formatSize2 switches unit at each 1024 boundary and keeps two decimals', () => {
	assert.equal(formatSize2(0), '0 B');
	assert.equal(formatSize2(1023), '1023 B');
	assert.equal(formatSize2(1024), '1.00 KB');
	assert.equal(formatSize2(1024 ** 2 - 1), '1024.00 KB');
	assert.equal(formatSize2(1024 ** 2), '1.00 MB');
	assert.equal(formatSize2(1.5 * 1024 ** 3), '1.50 GB');
	assert.equal(formatSize2(4.7 * 1024 ** 3), '4.70 GB');
	assert.equal(formatSize2(1024 ** 4), '1.00 TB');
	assert.equal(formatSize2(2048 * 1024 ** 4), '2048.00 TB');
	for (const bad of [-1, NaN, null, undefined, '5']) {
		assert.equal(formatSize2(bad), '–');
	}
});

test('formatRatio divides uploaded by size with two decimals', () => {
	assert.equal(formatRatio(92, 100), '0.92');
	assert.equal(formatRatio(322, 100), '3.22');
	assert.equal(formatRatio(1, 3), '0.33');
	assert.equal(formatRatio(0, 10), '0.00');
	assert.equal(formatRatio(5, 0), '–');
	assert.equal(formatRatio(undefined, 10), '–');
});

test('formatUtc shows date and minutes of an ISO UTC time', () => {
	assert.equal(formatUtc('2026-12-11T19:03:40Z'), '2026-12-11 19:03');
	for (const bad of [null, undefined, '', '2026-12-11', '2026-12-11T19:03:40+01:00']) {
		assert.equal(formatUtc(bad), '–');
	}
});
