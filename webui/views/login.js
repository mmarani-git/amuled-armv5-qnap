// The login view.
import { el } from '../dom.js';
import { formatSeconds } from '../format.js';

export function mountLogin(root, { api, onLoggedIn, message = '' }) {
	let countdown = null;
	let busy = false;
	let alive = true;
	let controller = null;

	const input = el('input', {
		id: 'password', name: 'password', type: 'password', autocomplete: 'current-password', required: true,
	});
	const submit = el('button', { type: 'submit', class: 'btn primary', text: 'Log in' });
	const info = el('p', { class: 'form-info', role: 'status' });
	const problem = el('p', { class: 'form-error', role: 'alert' });
	const heading = el('h1', { text: 'aMule', tabindex: '-1' });
	const form = el('form', { class: 'card login', autocomplete: 'on', novalidate: true },
		el('label', { for: 'password', text: 'EC password' }), input, submit, info, problem);
	root.replaceChildren(heading, form);
	problem.textContent = message;
	input.focus();

	function stopCountdown() {
		if (countdown !== null) {
			clearInterval(countdown);
			countdown = null;
		}
	}

	// Count down seconds, calling done() at zero.
	function countFrom(seconds, text, done) {
		stopCountdown();
		let left = seconds;
		const show = () => {
			info.textContent = text(left);
		};
		show();
		countdown = setInterval(() => {
			left--;
			if (left <= 0) {
				stopCountdown();
				info.textContent = '';
				done();
			} else {
				show();
			}
		}, 1000);
	}

	function setBusy(value) {
		busy = value;
		submit.disabled = value;
		input.readOnly = value;
	}

	async function attempt(password) {
		controller = new AbortController();
		setBusy(true);
		problem.textContent = '';
		info.textContent = 'Checking password (this can take several seconds on the NAS)';
		try {
			const token = await api.login(password, { signal: controller.signal });
			if (!alive) {
				return;
			}
			input.value = '';
			onLoggedIn(token);
			return;
		} catch (error) {
			if (!alive || error.kind === 'aborted') {
				return;
			}
			info.textContent = '';
			if (error.kind === 'unauthorized') {
				problem.textContent = 'Login failed. Check the password and try again.';
			} else if (error.kind === 'locked') {
				setBusy(true);
				problem.textContent = '';
				countFrom(error.retryAfter, (n) => `Too many failed attempts. Try again in ${formatSeconds(n)}.`, () => setBusy(false));
				return;
			} else if (error.kind === 'busy') {
				countFrom(error.retryAfter, (n) => `The daemon is busy, retrying in ${formatSeconds(n)}.`, () => attempt(password));
				return;
			} else if (error.kind === 'timeout') {
				problem.textContent = 'The daemon did not answer in time. Try again.';
			} else if (error.kind === 'network') {
				problem.textContent = 'Cannot reach the daemon. Check that it is running.';
			} else {
				problem.textContent = `Login failed: ${error.message}`;
			}
		}
		setBusy(false);
		input.focus();
	}

	form.addEventListener('submit', (event) => {
		event.preventDefault();
		if (busy) {
			return;
		}
		if (input.value === '') {
			problem.textContent = 'Enter the password.';
			input.focus();
			return;
		}
		attempt(input.value);
	});

	return {
		unmount() {
			alive = false;
			stopCountdown();
			controller?.abort();
			input.value = '';
		},
	};
}
