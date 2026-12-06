// Deterministic timers for the poller and the API client.
export function fakeClock() {
	let now = 0;
	let nextId = 1;
	const timers = new Map();
	return {
		setTimer(fn, ms) {
			const id = nextId++;
			timers.set(id, { at: now + ms, fn });
			return id;
		},
		clearTimer(id) {
			timers.delete(id);
		},
		get pending() {
			return timers.size;
		},
		get now() {
			return now;
		},
		// Advance time, running due timers in order and letting promises settle after each.
		async advance(ms) {
			const end = now + ms;
			for (;;) {
				let due = null;
				for (const [id, timer] of timers) {
					if (timer.at <= end && (due === null || timer.at < due[1].at)) {
						due = [id, timer];
					}
				}
				if (due === null) {
					break;
				}
				timers.delete(due[0]);
				now = Math.max(now, due[1].at);
				due[1].fn();
				await settle();
			}
			now = end;
			await settle();
		},
	};
}

export async function settle() {
	for (let i = 0; i < 20; i++) {
		await Promise.resolve();
	}
}
