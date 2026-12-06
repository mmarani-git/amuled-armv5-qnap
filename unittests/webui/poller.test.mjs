import assert from 'node:assert/strict';
import test from 'node:test';

import { createPoller } from '../../webui/poller.js';
import { fakeClock, settle } from './clock.mjs';

function setup(taskImpl, options = {}) {
	const clock = fakeClock();
	const page = { visible: true, handlers: new Set() };
	const log = { runs: 0, errors: [], successes: 0 };
	const poller = createPoller({
		interval: 3000,
		task: async () => {
			log.runs++;
			return taskImpl(log.runs);
		},
		isVisible: () => page.visible,
		onVisibilityChange: (handler) => {
			page.handlers.add(handler);
			return () => page.handlers.delete(handler);
		},
		onSuccess: () => log.successes++,
		onError: (error, delay) => log.errors.push([error, delay]),
		setTimer: clock.setTimer,
		clearTimer: clock.clearTimer,
		...options,
	});
	const setVisible = (visible) => {
		page.visible = visible;
		page.handlers.forEach((h) => h());
	};
	return { clock, page, log, poller, setVisible };
}

test('runs at once, then every interval', async () => {
	const { clock, log, poller } = setup(() => {});
	poller.start();
	await settle();
	assert.equal(log.runs, 1);
	await clock.advance(2999);
	assert.equal(log.runs, 1);
	await clock.advance(1);
	assert.equal(log.runs, 2);
	await clock.advance(9000);
	assert.equal(log.runs, 5);
	assert.equal(log.successes, 5);
});

test('never overlaps: the next tick waits for the call to finish', async () => {
	let release;
	const { clock, log, poller } = setup((n) => (n === 1 ? new Promise((r) => { release = r; }) : undefined));
	poller.start();
	await clock.advance(20000);
	assert.equal(log.runs, 1);
	assert.equal(clock.pending, 0);
	release();
	await settle();
	assert.equal(clock.pending, 1);
	await clock.advance(3000);
	assert.equal(log.runs, 2);
});

test('refresh is skipped while a call is in flight', async () => {
	let release;
	const { log, poller } = setup((n) => (n === 1 ? new Promise((r) => { release = r; }) : undefined));
	poller.start();
	poller.refresh();
	poller.refresh();
	assert.equal(log.runs, 1);
	release();
	await settle();
	poller.refresh();
	await settle();
	assert.equal(log.runs, 2);
});

test('hidden page: no calls and no timer; visible again: immediate refresh', async () => {
	const { clock, log, poller, setVisible } = setup(() => {});
	poller.start();
	await settle();
	setVisible(false);
	assert.equal(clock.pending, 0);
	await clock.advance(60000);
	assert.equal(log.runs, 1);
	setVisible(true);
	await settle();
	assert.equal(log.runs, 2);
	await clock.advance(3000);
	assert.equal(log.runs, 3);
});

test('starting while hidden waits for visibility', async () => {
	const { clock, log, poller, setVisible, page } = setup(() => {});
	page.visible = false;
	poller.start();
	await clock.advance(10000);
	assert.equal(log.runs, 0);
	setVisible(true);
	await settle();
	assert.equal(log.runs, 1);
});

test('a call finishing while hidden does not reschedule', async () => {
	let release;
	const { clock, log, poller, setVisible } = setup(() => new Promise((r) => { release = r; }));
	poller.start();
	setVisible(false);
	release();
	await settle();
	assert.equal(clock.pending, 0);
	assert.equal(log.runs, 1);
});

test('failures back off exponentially up to 30 s and reset on success', async () => {
	const fail = new Error('down');
	let failing = true;
	const { clock, log, poller } = setup(() => {
		if (failing) {
			throw fail;
		}
	});
	poller.start();
	await settle();
	assert.deepEqual(log.errors.map((e) => e[1]), [6000]);
	await clock.advance(6000);
	await clock.advance(12000);
	await clock.advance(24000);
	await clock.advance(30000);
	await clock.advance(30000);
	assert.deepEqual(log.errors.map((e) => e[1]), [6000, 12000, 24000, 30000, 30000, 30000]);
	assert.equal(log.runs, 6);
	failing = false;
	await clock.advance(30000);
	assert.equal(log.successes, 1);
	assert.equal(poller.failures, 0);
	await clock.advance(3000);
	assert.equal(log.runs, 8);
});

test('Retry-After from the error sets the delay, capped at the maximum', async () => {
	let delay = 7;
	const { clock, log, poller } = setup(() => {
		throw Object.assign(new Error('busy'), { retryAfter: delay });
	});
	poller.start();
	await settle();
	assert.equal(log.errors[0][1], 7000);
	await clock.advance(7000);
	delay = 600;
	await clock.advance(7000);
	assert.equal(log.errors[1][1], 7000);
	delay = 600;
	await clock.advance(7000);
	assert.equal(log.errors.at(-1)[1], 30000);
});

test('becoming visible after failures retries at once and resets the backoff', async () => {
	const { clock, log, poller, setVisible } = setup(() => {
		throw new Error('down');
	});
	poller.start();
	await settle();
	await clock.advance(6000);
	await clock.advance(12000);
	setVisible(false);
	setVisible(true);
	await settle();
	assert.equal(log.runs, 4);
	assert.equal(log.errors.at(-1)[1], 6000);
});

test('stop clears the timer, ignores a late result and can restart', async () => {
	let release;
	const { clock, log, poller } = setup((n) => (n === 1 ? new Promise((r) => { release = r; }) : undefined));
	poller.start();
	poller.stop();
	release();
	await settle();
	assert.equal(log.successes, 0);
	assert.equal(clock.pending, 0);
	await clock.advance(10000);
	assert.equal(log.runs, 1);
	poller.start();
	await settle();
	assert.equal(log.runs, 2);
	poller.stop();
	assert.equal(clock.pending, 0);
});

test('stop inside the task prevents rescheduling', async () => {
	let holder;
	const { clock, log, poller } = setup(() => holder.stop());
	holder = poller;
	poller.start();
	await settle();
	assert.equal(clock.pending, 0);
	assert.equal(log.runs, 1);
});

test('stop removes the visibility listener', async () => {
	const { page, poller } = setup(() => {});
	poller.start();
	assert.equal(page.handlers.size, 1);
	poller.stop();
	assert.equal(page.handlers.size, 0);
});
