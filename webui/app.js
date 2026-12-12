// Bootstrap: session, router and the shell around the views.
import { createClient } from './api.js';
import { confirmDialog } from './dom.js';
import { createPoller } from './poller.js';
import * as downloads from './views/downloads.js';
import { mountLogin } from './views/login.js';
import * as search from './views/search.js';
import { createStatusBar } from './views/status.js';
import * as uploadStats from './views/upload-stats.js';
import * as uploads from './views/uploads.js';

const TOKEN_KEY = 'amule.token';
const ROUTES = { downloads, uploads, 'upload-stats': uploadStats, search };
const TITLES = { downloads: 'Downloads', uploads: 'Uploads', 'upload-stats': 'Upload stats', search: 'Search' };
const $ = (id) => document.getElementById(id);

let memoryToken = null;
const session = {
	get() {
		try {
			return sessionStorage.getItem(TOKEN_KEY) || memoryToken;
		} catch (error) {
			return memoryToken;
		}
	},
	set(token) {
		memoryToken = token;
		try {
			sessionStorage.setItem(TOKEN_KEY, token);
		} catch (error) {
			// the in-memory copy still works for this page
		}
	},
	clear() {
		memoryToken = null;
		try {
			sessionStorage.removeItem(TOKEN_KEY);
		} catch (error) {
			// nothing to clear
		}
	},
};

const api = createClient({
	getToken: () => session.get(),
	onUnauthorized: () => logout('Session expired, please log in again.'),
});

const pollers = new Set();
const failing = new Map();
let view = null;
let loginView = null;
let statusBar = null;
let noticeTimer = null;

function showConnection() {
	const banner = $('conn');
	if (failing.size === 0) {
		banner.hidden = true;
		return;
	}
	const errors = [...failing.values()];
	const lost = errors.some((e) => e.kind === 'network' || e.kind === 'timeout');
	const busy = errors.some((e) => e.kind === 'busy');
	banner.textContent = lost ? 'Connection lost, retrying…'
		: busy ? 'The daemon is busy, retrying…'
			: `Error from the daemon: ${errors[0].message}`;
	banner.hidden = false;
}

function notice(text, isError = false) {
	const node = $('notice');
	clearTimeout(noticeTimer);
	node.textContent = '';
	node.className = isError ? 'notice error' : 'notice';
	// Clearing first makes a repeated message announce again.
	noticeTimer = setTimeout(() => {
		node.textContent = text;
	}, 50);
}

// A poller that reports failures in the connection banner; the caller starts it.
function poll(source, task, interval) {
	const poller = createPoller({
		task,
		interval,
		onSuccess: () => {
			if (failing.delete(source)) {
				showConnection();
			}
		},
		onError: (error) => {
			if (error.kind === 'unauthorized' || error.kind === 'aborted') {
				return;
			}
			failing.set(source, error);
			showConnection();
		},
	});
	const stop = poller.stop;
	poller.stop = () => {
		stop();
		pollers.delete(poller);
		if (failing.delete(source)) {
			showConnection();
		}
	};
	pollers.add(poller);
	return poller;
}

const ctx = { api, poll, notice };

function unmountView() {
	view?.unmount();
	view = null;
}

function route() {
	const name = location.hash.replace(/^#\//, '');
	const known = Object.hasOwn(ROUTES, name);
	const current = known ? name : 'downloads';
	if (!known) {
		history.replaceState(null, '', '#/downloads');
	}
	unmountView();
	clearTimeout(noticeTimer);
	$('notice').textContent = '';
	const main = $('main');
	view = ROUTES[current].mount(main, ctx);
	document.title = `${TITLES[current]} – aMule`;
	for (const link of document.querySelectorAll('nav a')) {
		if (link.dataset.route === current) {
			link.setAttribute('aria-current', 'page');
		} else {
			link.removeAttribute('aria-current');
		}
	}
	main.querySelector('h2')?.focus();
}

function enterApp() {
	loginView?.unmount();
	loginView = null;
	$('top').hidden = false;
	statusBar = createStatusBar($('status'));
	poll('stats', async () => statusBar.update(await api.stats()), 3000).start();
	route();
}

function showLogin(message = '') {
	$('top').hidden = true;
	$('conn').hidden = true;
	$('notice').textContent = '';
	document.title = 'Log in – aMule';
	loginView = mountLogin($('main'), {
		api,
		message,
		onLoggedIn: (token) => {
			session.set(token);
			history.replaceState(null, '', '#/downloads');
			enterApp();
		},
	});
}

function logout(message = '') {
	if (!statusBar) {
		return;
	}
	for (const poller of [...pollers]) {
		poller.stop();
	}
	unmountView();
	search.reset();
	session.clear();
	failing.clear();
	statusBar = null;
	$('conn').hidden = true;
	showLogin(message);
}

function isLocalHost(host) {
	return host === 'localhost' || host.endsWith('.localhost') || host.startsWith('127.') || host === '[::1]';
}

if (location.protocol === 'http:' && !isLocalHost(location.hostname)) {
	$('http-warning').hidden = false;
}

$('logout').addEventListener('click', () => logout());
window.addEventListener('hashchange', () => {
	if (statusBar) {
		route();
	}
});

if (session.get()) {
	enterApp();
} else {
	showLogin();
}
