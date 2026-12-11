import assert from 'node:assert/strict';
import test from 'node:test';

import { DEFAULT_SORT, SORT_FIELDS, sortFiles } from '../../webui/upload-stats-sort.js';

const files = [
	{ name: 'b.avi', size: 200, uploaded: 100, requests: 5, accepted: 4, last_uploaded_utc: '2026-12-11T15:55:35Z', shared_since_utc: null },
	{ name: 'a.mkv', size: 100, uploaded: 300, requests: 9, accepted: 9, last_uploaded_utc: '2026-12-11T19:03:40Z', shared_since_utc: '2026-12-04T19:14:47Z' },
	{ name: 'c.iso', size: 0, uploaded: 100, requests: 1, accepted: 1, last_uploaded_utc: null, shared_since_utc: '2026-11-02T14:18:00Z' },
];
const names = (list) => list.map((f) => f.name);

test('default sort is uploaded bytes, descending, ties by name', () => {
	assert.deepEqual(DEFAULT_SORT, { key: 'uploaded', dir: 'desc' });
	assert.deepEqual(names(sortFiles(files, DEFAULT_SORT)), ['a.mkv', 'b.avi', 'c.iso']);
	assert.deepEqual(names(sortFiles(files, { key: 'uploaded', dir: 'asc' })), ['b.avi', 'c.iso', 'a.mkv']);
});

test('every offered field sorts both ways without throwing', () => {
	for (const { key } of SORT_FIELDS) {
		for (const dir of ['asc', 'desc']) {
			assert.equal(sortFiles(files, { key, dir }).length, files.length);
		}
	}
	assert.deepEqual(names(sortFiles(files, { key: 'name', dir: 'asc' })), ['a.mkv', 'b.avi', 'c.iso']);
	assert.deepEqual(names(sortFiles(files, { key: 'name', dir: 'desc' })), ['c.iso', 'b.avi', 'a.mkv']);
});

test('ratio is computed and dates compare in time order; missing values go last', () => {
	assert.deepEqual(names(sortFiles(files, { key: 'ratio', dir: 'desc' })), ['a.mkv', 'b.avi', 'c.iso']);
	assert.deepEqual(names(sortFiles(files, { key: 'ratio', dir: 'asc' })), ['b.avi', 'a.mkv', 'c.iso']);
	assert.deepEqual(names(sortFiles(files, { key: 'last_uploaded_utc', dir: 'asc' })), ['b.avi', 'a.mkv', 'c.iso']);
	assert.deepEqual(names(sortFiles(files, { key: 'shared_since_utc', dir: 'desc' })), ['a.mkv', 'c.iso', 'b.avi']);
});

test('sorting does not modify the input', () => {
	const before = names(files);
	sortFiles(files, { key: 'size', dir: 'asc' });
	assert.deepEqual(names(files), before);
});
