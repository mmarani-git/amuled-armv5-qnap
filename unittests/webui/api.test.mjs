import assert from 'node:assert/strict';
import test from 'node:test';

import { ApiError, createClient, parseRetryAfter } from '../../webui/api.js';
import { fakeClock } from './clock.mjs';

const hash = 'ab'.repeat(16);

function reply(status, body, headers = {}) {
	return {
		status,
		ok: status >= 200 && status < 300,
		headers: { get: (name) => headers[name] ?? null },
		json: async () => {
			if (body === undefined) {
				throw new SyntaxError('no body');
			}
			return body;
		},
	};
}

function setup(handler, options = {}) {
	const clock = fakeClock();
	const calls = [];
	const unauthorized = [];
	const fetchFn = (path, init) => {
		calls.push({ path, init });
		return new Promise((resolve, reject) => {
			init.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
			Promise.resolve(handler(path, init, calls.length)).then(resolve, reject);
		});
	};
	const client = createClient({
		fetchFn, getToken: () => ('token' in options ? options.token : 'tok'), onUnauthorized: () => unauthorized.push(1),
		setTimer: clock.setTimer, clearTimer: clock.clearTimer, now: () => 0,
	});
	return { client, clock, calls, unauthorized };
}

test('sends the bearer token and JSON, never in the URL', async () => {
	const { client, calls } = setup(() => reply(202, { hash, status: 'queued' }));
	assert.deepEqual(await client.addDownload(hash), { hash, status: 'queued' });
	const { path, init } = calls[0];
	assert.equal(path, '/downloads');
	assert.equal(init.method, 'POST');
	assert.equal(init.headers.Authorization, 'Bearer tok');
	assert.equal(init.headers['Content-Type'], 'application/json');
	assert.equal(init.body, JSON.stringify({ hash }));
	assert.equal(init.credentials, 'omit');
	assert.ok(!path.includes('tok'));
});

test('no Authorization header without a token or for login', async () => {
	const none = setup(() => reply(200, {}), { token: null });
	await none.client.stats();
	assert.equal(none.calls[0].init.headers.Authorization, undefined);
	const login = setup(() => reply(200, { token: 'x'.repeat(64), expires_in: 3600 }));
	assert.equal(await login.client.login('secret'), 'x'.repeat(64));
	assert.equal(login.calls[0].init.headers.Authorization, undefined);
	assert.deepEqual(JSON.parse(login.calls[0].init.body), { password: 'secret' });
});

test('401 is unauthorized and notifies only when a token was sent', async () => {
	const a = setup(() => reply(401, { error: 'unauthorized' }));
	await assert.rejects(a.client.stats(), { kind: 'unauthorized', status: 401 });
	assert.equal(a.unauthorized.length, 1);
	const b = setup(() => reply(401, { error: 'bad password' }));
	await assert.rejects(b.client.login('nope'), { kind: 'unauthorized' });
	assert.equal(b.unauthorized.length, 0);
});

test('429 and 503 carry Retry-After', async () => {
	const locked = setup(() => reply(429, { error: 'locked' }, { 'Retry-After': '42' }));
	await assert.rejects(locked.client.login('x'), { kind: 'locked', retryAfter: 42 });
	const busy = setup(() => reply(503, { error: 'busy' }, { 'Retry-After': '1' }));
	await assert.rejects(busy.client.stats(), { kind: 'busy', retryAfter: 1, status: 503 });
	const noHeader = setup(() => reply(503, { error: 'busy' }));
	await assert.rejects(noHeader.client.stats(), { kind: 'busy', retryAfter: 1 });
	const gateway = setup(() => reply(504, { error: 'timeout' }));
	await assert.rejects(gateway.client.downloadAction(hash, 'pause'), { kind: 'busy', status: 504 });
});

test('other statuses keep the daemon message', async () => {
	const { client } = setup(() => reply(409, { error: 'Kad is not running' }));
	await assert.rejects(client.startSearch({ q: 'a' }), (e) => e.kind === 'http' && e.status === 409 && e.message === 'Kad is not running');
	const odd = setup(() => reply(500, undefined));
	await assert.rejects(odd.client.stats(), (e) => e.kind === 'http' && e.message === 'HTTP 500');
});

test('204 yields null and a malformed success body is a protocol error', async () => {
	assert.equal(await setup(() => reply(204)).client.stopSearch(), null);
	await assert.rejects(setup(() => reply(200, undefined)).client.stats(), { kind: 'protocol' });
	await assert.rejects(setup(() => reply(200, {})).client.login('x'), { kind: 'protocol' });
});

test('network failure and timeouts are classified', async () => {
	const down = setup(() => {
		throw new TypeError('failed to fetch');
	});
	await assert.rejects(down.client.stats(), { kind: 'network' });
	const slow = setup(() => new Promise(() => {}));
	const pending = assert.rejects(slow.client.stats(), { kind: 'timeout' });
	await slow.clock.advance(14999);
	assert.equal(slow.clock.pending, 1);
	await slow.clock.advance(1);
	await pending;
	assert.equal(slow.clock.pending, 0);
});

test('login waits up to 90 seconds', async () => {
	const { client, clock } = setup(() => new Promise(() => {}));
	const pending = assert.rejects(client.login('x'), { kind: 'timeout' });
	await clock.advance(89999);
	assert.equal(clock.pending, 1);
	await clock.advance(1);
	await pending;
});

test('the caller can abort a request', async () => {
	const { client } = setup(() => new Promise(() => {}));
	const controller = new AbortController();
	const pending = assert.rejects(client.stats({ signal: controller.signal }), { kind: 'aborted' });
	controller.abort();
	await pending;
});

test('the timer is cleared after a normal answer', async () => {
	const { client, clock } = setup(() => reply(200, {}));
	await client.stats();
	assert.equal(clock.pending, 0);
});

test('hashes are validated before they reach a URL', async () => {
	const { client, calls } = setup(() => reply(200, {}));
	for (const bad of ['', 'AB'.repeat(16), 'a'.repeat(31), '../x', `${hash}/cancel`, null, 5]) {
		assert.throws(() => client.downloadAction(bad, 'pause'), (e) => e instanceof ApiError && e.status === 400);
		assert.throws(() => client.addDownload(bad), ApiError);
	}
	assert.throws(() => client.downloadAction(hash, 'format'), ApiError);
	assert.equal(calls.length, 0);
	await client.downloadAction(hash, 'cancel');
	assert.equal(calls[0].path, `/downloads/${hash}/cancel`);
	assert.equal(calls[0].init.body, undefined);
});

test('search paging builds an integer query', async () => {
	const { client, calls } = setup(() => reply(200, {}));
	await client.searchPage(50.9, 50);
	assert.equal(calls[0].path, '/search?offset=50&limit=50');
});

test('upload stats calls wait for calculation and allow a longer result download', async () => {
	const { client, calls } = setup(() => reply(200, {}));
	await client.startUploadStats();
	await client.uploadStats();
	assert.deepEqual(calls.map((c) => [c.init.method, c.path]), [
		['POST', '/upload-stats'], ['GET', '/upload-stats'],
	]);
	const slow = setup(() => new Promise(() => {}));
	const pending = assert.rejects(slow.client.uploadStats(), { kind: 'timeout' });
	await slow.clock.advance(59999);
	assert.equal(slow.clock.pending, 1);
	await slow.clock.advance(1);
	await pending;
	assert.equal(slow.calls[0].path, '/upload-stats');
	const calculation = setup(() => new Promise(() => {}));
	const calculating = assert.rejects(calculation.client.startUploadStats(), { kind: 'timeout' });
	await calculation.clock.advance(319999);
	assert.equal(calculation.clock.pending, 1);
	await calculation.clock.advance(1);
	await calculating;
});

test('parseRetryAfter', () => {
	assert.equal(parseRetryAfter('7'), 7);
	assert.equal(parseRetryAfter('0'), 1);
	assert.equal(parseRetryAfter('999999'), 3600);
	assert.equal(parseRetryAfter(null), null);
	assert.equal(parseRetryAfter('soon'), null);
	assert.equal(parseRetryAfter('-5'), null);
	assert.equal(parseRetryAfter('Thu, 01 Jan 1970 00:01:00 GMT', 0), 60);
});
