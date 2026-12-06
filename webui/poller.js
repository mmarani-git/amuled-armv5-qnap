// Visibility-aware, non-overlapping poller with exponential backoff.
//
// task() is awaited; a throw counts as a failure. After a success the next run is `interval` ms
// later; after the n-th consecutive failure it is min(maxBackoff, interval * 2^n) ms later, or the
// error's retryAfter seconds when it carries one. While the page is hidden nothing runs and no
// timer is pending; becoming visible runs the task at once.

export function createPoller({
	task,
	interval,
	maxBackoff = 30000,
	isVisible = () => globalThis.document.visibilityState === 'visible',
	onVisibilityChange = (handler) => {
		globalThis.document.addEventListener('visibilitychange', handler);
		return () => globalThis.document.removeEventListener('visibilitychange', handler);
	},
	onSuccess = () => {},
	onError = () => {},
	setTimer = (fn, ms) => setTimeout(fn, ms),
	clearTimer = (id) => clearTimeout(id),
}) {
	let running = false;
	let inFlight = false;
	let timer = null;
	let failures = 0;
	let generation = 0;
	let unsubscribe = null;

	function cancelTimer() {
		if (timer !== null) {
			clearTimer(timer);
			timer = null;
		}
	}

	function schedule(delay) {
		cancelTimer();
		if (running && isVisible()) {
			timer = setTimer(tick, delay);
		}
	}

	async function tick() {
		timer = null;
		if (!running || inFlight || !isVisible()) {
			return;
		}
		inFlight = true;
		const mine = generation;
		let delay = interval;
		try {
			await task();
			if (mine !== generation) {
				return;
			}
			failures = 0;
			onSuccess();
		} catch (error) {
			if (mine !== generation) {
				return;
			}
			failures++;
			delay = Number.isFinite(error?.retryAfter) && error.retryAfter > 0
				? Math.min(maxBackoff, error.retryAfter * 1000)
				: Math.min(maxBackoff, interval * 2 ** failures);
			onError(error, delay);
		} finally {
			if (mine === generation) {
				inFlight = false;
			}
		}
		if (mine === generation) {
			schedule(delay);
		}
	}

	return {
		start() {
			if (running) {
				return;
			}
			running = true;
			failures = 0;
			unsubscribe = onVisibilityChange(() => {
				if (!running) {
					return;
				}
				if (isVisible()) {
					failures = 0;
					cancelTimer();
					tick();
				} else {
					cancelTimer();
				}
			});
			if (isVisible()) {
				tick();
			}
		},
		// Run now unless a call is in flight or the page is hidden.
		refresh() {
			if (running && isVisible() && !inFlight) {
				cancelTimer();
				tick();
			}
		},
		stop() {
			running = false;
			generation++;
			inFlight = false;
			cancelTimer();
			if (unsubscribe) {
				unsubscribe();
				unsubscribe = null;
			}
		},
		get running() {
			return running;
		},
		get failures() {
			return failures;
		},
	};
}
