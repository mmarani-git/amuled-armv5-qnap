#!/usr/bin/env node
// End-to-end test of the web UI in a real headless browser against the isolated fixture daemon.
//
//   node scripts/webui-e2e.mjs [--browser chrome|edge|PATH] [--kind windows|linux] [--shots DIR]
//                              [--modules DIR] [--url http://127.0.0.1:14714] [--quick] [--embedded]
//
// puppeteer-core is not part of the repo: install it in a scratch directory (npm install
// puppeteer-core) and point --modules at its node_modules (default
// ~/amuled-ts212-build/webui-e2e/node_modules). The script starts scripts/webui-dev-fixture.py,
// drives the browser (see scripts/webui-e2e-browser.mjs for how a Windows browser is reached from
// WSL), writes screenshots to --shots (default ~/amuled-ts212-build/webui-shots) and exits non-zero
// when a check fails. --quick shortens the cadence measurements; --embedded makes the fixture serve
// the UI compiled into the daemon instead of the webui/ directory.
import { spawn } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { launchBrowser } from './webui-e2e-browser.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const opt = (name, fallback) => {
	const i = process.argv.indexOf(`--${name}`);
	return i >= 0 ? process.argv[i + 1] : fallback;
};
const flag = (name) => process.argv.includes(`--${name}`);
const home = os.homedir();
const BROWSERS = {
	chrome: '/mnt/c/Program Files/Google/Chrome/Application/chrome.exe',
	edge: '/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
};
const browserArg = opt('browser', 'chrome');
const executable = BROWSERS[browserArg] ?? browserArg;
const kind = opt('kind', executable.endsWith('.exe') ? 'windows' : 'linux');
const shots = opt('shots', path.join(home, 'amuled-ts212-build', 'webui-shots'));
const modules = opt('modules', path.join(home, 'amuled-ts212-build', 'webui-e2e', 'node_modules'));
const tag = browserArg === 'chrome' ? '' : `-${browserArg.split('/').pop().replace(/\W/g, '')}`;
const quick = flag('quick');
const PORT = 14714;
const BASE = opt('url', `http://127.0.0.1:${PORT}`);
const ALIAS = `http://amule-nas.test:${PORT}`; // maps to 127.0.0.1: a non-loopback host name
const PASSWORD = 'regression';
mkdirSync(shots, { recursive: true });

const puppeteer = createRequire(path.join(modules, 'x.js'))('puppeteer-core');
const results = [];
function check(name, ok, detail = '') {
	results.push({ name, ok: Boolean(ok), detail });
	console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok || !detail ? '' : `  [${detail}]`}`);
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---- fixture -------------------------------------------------------------------------------
const fixture = spawn('python3', [path.join(here, 'webui-dev-fixture.py'), '--rest-port', String(PORT), ...(flag('embedded') ? ['--embedded'] : [])], {
	stdio: ['pipe', 'pipe', 'inherit'],
});
let fixtureOut = '';
const fixtureWaiters = [];
fixture.stdout.on('data', (chunk) => {
	fixtureOut += chunk;
	process.stdout.write(`[fixture] ${chunk}`);
	for (const w of [...fixtureWaiters]) {
		if (fixtureOut.includes(w.word)) {
			fixtureWaiters.splice(fixtureWaiters.indexOf(w), 1);
			w.resolve();
		}
	}
});
function fixtureWait(word, ms = 240000) {
	return new Promise((resolve, reject) => {
		fixtureOut = '';
		const timer = setTimeout(() => reject(new Error(`fixture: no ${word}`)), ms);
		fixtureWaiters.push({ word, resolve: () => { clearTimeout(timer); resolve(); } });
	});
}
const fixtureReady = fixtureWait('READY');

let handle = null;
async function finish(code) {
	try {
		fixture.stdin.write('quit\n');
	} catch (error) {
		// already gone
	}
	if (handle) {
		await handle.close();
	}
	await Promise.race([new Promise((r) => fixture.on('exit', r)), sleep(40000)]);
	fixture.kill();
	const failed = results.filter((r) => !r.ok);
	console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
	for (const f of failed) {
		console.log(`FAILED: ${f.name} ${f.detail}`);
	}
	process.exit(code ?? (failed.length ? 1 : 0));
}
process.on('SIGINT', () => finish(2));

// ---- page helpers --------------------------------------------------------------------------
const API = /^\/(stats|downloads|uploads|search|login)/;
const log = []; // every API request: {t, method, path}
const inflight = new Map();
const maxInflight = new Map();
const consoleErrors = [];
const otherFailures = [];
const overrides = new Map(); // "METHOD /path" -> async (request) => handled?

async function newPage(context, viewport, { mobile = false, scheme = 'light' } = {}) {
	const page = await context.newPage();
	await page.setViewport({ ...viewport, deviceScaleFactor: mobile ? 2 : 1, isMobile: mobile, hasTouch: mobile });
	await page.emulateMediaFeatures([{ name: 'prefers-color-scheme', value: scheme }]);
	await page.evaluateOnNewDocument(() => {
		window.__csp = [];
		document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(`${e.violatedDirective} ${e.blockedURI}`));
	});
	page.on('console', (msg) => {
		const message = msg.text();
		if (msg.type() === 'error' && !message.startsWith('Failed to load resource')
			&& !message.startsWith('The Cross-Origin-Opener-Policy header has been ignored')) { // expected over plain http from a non-loopback name
			consoleErrors.push(message);
		}
	});
	page.on('pageerror', (error) => consoleErrors.push(`pageerror: ${error.message}`));
	await page.setRequestInterception(true);
	page.on('request', async (request) => {
		const url = new URL(request.url());
		if (API.test(url.pathname)) {
			log.push({ t: Date.now(), method: request.method(), path: url.pathname, query: url.search });
			const key = `${request.method()} ${url.pathname}`;
			inflight.set(key, (inflight.get(key) ?? 0) + 1);
			maxInflight.set(key, Math.max(maxInflight.get(key) ?? 0, inflight.get(key)));
		}
		const hook = overrides.get(`${request.method()} ${url.pathname}`);
		try {
			if (hook && await hook(request)) {
				return;
			}
			await request.continue();
		} catch (error) {
			// the page went away or the request was already handled
		}
	});
	const done = (request) => {
		const url = new URL(request.url());
		const key = `${request.method()} ${url.pathname}`;
		if (inflight.has(key)) {
			inflight.set(key, Math.max(0, inflight.get(key) - 1));
		}
	};
	page.on('requestfinished', done);
	page.on('requestfailed', (request) => {
		done(request);
		const url = new URL(request.url());
		if (!API.test(url.pathname) && !request.failure()?.errorText.includes('ABORTED')) {
			otherFailures.push(`${url.pathname} ${request.failure()?.errorText}`);
		}
	});
	return page;
}

const count = (re, since, until = Infinity) => log.filter((r) => re.test(`${r.method} ${r.path}`) && r.t >= since && r.t < until).length;
const text = (page, selector) => page.$eval(selector, (e) => e.textContent).catch(() => null);
const waitText = (page, selector, re, timeout = 20000) => page.waitForFunction(
	(s, source) => { const e = document.querySelector(s); return e && new RegExp(source).test(e.textContent); },
	{ timeout }, selector, re.source);
const shot = (page, name) => page.screenshot({ path: path.join(shots, `${name}${tag}.png`), fullPage: false });
const tokenOf = (page) => page.evaluate(() => sessionStorage.getItem('amule.token'));
const clickButton = (page, label) => page.evaluate((l) => [...document.querySelectorAll('button')].find((b) => b.textContent.startsWith(l)).click(), label);

async function login(page, password = PASSWORD) {
	await page.waitForSelector('#password');
	await page.type('#password', password);
	await page.click('form.login button[type=submit]');
}

async function setHidden(page, hidden) {
	await page.evaluate((h) => {
		Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (h ? 'hidden' : 'visible') });
		Object.defineProperty(document, 'hidden', { configurable: true, get: () => h });
		document.dispatchEvent(new Event('visibilitychange'));
	}, hidden);
}

async function noHorizontalScroll(page, label) {
	const m = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth }));
	check(`no horizontal scroll: ${label}`, m.sw <= m.iw, `scrollWidth ${m.sw} > ${m.iw}`);
}

async function touchTargets(page, label) {
	const small = await page.evaluate(() => {
		const out = [];
		for (const e of document.querySelectorAll('button, a[href], input:not([type=hidden]), select')) {
			const r = e.getBoundingClientRect();
			if (r.width === 0 || r.height === 0) {
				continue;
			}
			const box = e.type === 'checkbox' ? e.closest('label').getBoundingClientRect() : r;
			if (box.height < 43.5 || box.width < 43.5) {
				out.push(`${e.tagName}${e.id ? `#${e.id}` : ''} ${Math.round(box.width)}x${Math.round(box.height)}`);
			}
		}
		return out;
	});
	check(`touch targets >= 44px: ${label}`, small.length === 0, small.slice(0, 5).join(', '));
}

async function labelsOk(page, label) {
	const bad = await page.evaluate(() => [...document.querySelectorAll('input:not([type=hidden]), select, textarea')]
		.filter((e) => e.getBoundingClientRect().width > 0 && !(e.labels?.length || e.getAttribute('aria-label') || e.getAttribute('aria-labelledby')))
		.map((e) => e.outerHTML.slice(0, 80)));
	check(`every visible input has a label: ${label}`, bad.length === 0, bad.join(' | '));
}

// ---- the run ---------------------------------------------------------------------------------
try {
	await fixtureReady;
	handle = await launchBrowser(puppeteer, {
		executable, kind, args: ['--host-resolver-rules=MAP amule-nas.test 127.0.0.1'],
	});
	const browser = handle.browser;
	console.log(`browser: ${await browser.version()}`);
	const desktop = { width: 1280, height: 800 };
	const phone = { width: 390, height: 844 };

	// ======== desktop ========
	let context = await browser.createBrowserContext();
	let page = await newPage(context, desktop);
	await page.goto(`${BASE}/`, { waitUntil: 'networkidle0' });
	check('login view shown first', await page.$('form.login #password') !== null);
	check('password input is type=password with autocomplete=current-password',
		await page.$eval('#password', (e) => e.type === 'password' && e.autocomplete === 'current-password'));
	check('no http warning on loopback', await page.$eval('#http-warning', (e) => e.hidden));
	const csp = await page.evaluate(() => window.__csp);
	check('no CSP violations on load', csp.length === 0, JSON.stringify(csp));
	check('stylesheet applied (CSP allows /ui/style.css)', await page.evaluate(() => getComputedStyle(document.body).backgroundColor !== 'rgba(0, 0, 0, 0)'));
	await labelsOk(page, 'login');
	await shot(page, 'login-desktop');

	// wrong password: a real 401
	await login(page, 'definitely-wrong');
	await waitText(page, '.form-error', /Login failed/);
	check('wrong password shows a generic error', true);
	check('error does not echo the password', !(await text(page, '.form-error')).includes('definitely-wrong'));
	check('no token after a failed login', (await tokenOf(page)) === null);
	await shot(page, 'login-error-desktop');

	// 429 locked out (faked): countdown from Retry-After, then the form works again
	overrides.set('POST /login', async (request) => {
		overrides.delete('POST /login');
		await request.respond({ status: 429, headers: { 'Retry-After': '3' }, contentType: 'application/json', body: '{"error":"locked out"}' });
		return true;
	});
	await page.$eval('#password', (e) => { e.value = ''; });
	await page.type('#password', 'x');
	await page.click('form.login button[type=submit]');
	await waitText(page, '.form-info', /Too many failed attempts. Try again in/);
	check('429 shows a Retry-After countdown and disables the button', await page.$eval('form.login button', (b) => b.disabled));
	await shot(page, 'login-locked-desktop');
	await page.waitForFunction(() => !document.querySelector('form.login button').disabled, { timeout: 10000 });
	check('the form unlocks when the countdown ends', true);

	// 503 busy (faked once): honours Retry-After, retries by itself, then the real login succeeds
	overrides.set('POST /login', async (request) => {
		overrides.delete('POST /login');
		await request.respond({ status: 503, headers: { 'Retry-After': '2' }, contentType: 'application/json', body: '{"error":"busy"}' });
		return true;
	});
	await page.$eval('#password', (e) => { e.value = ''; });
	await page.type('#password', PASSWORD);
	const loginStart = Date.now();
	await page.click('form.login button[type=submit]');
	await waitText(page, '.form-info', /busy, retrying in/);
	check('503 shows a busy message', true);
	await page.waitForSelector('#top:not([hidden])', { timeout: 60000 });
	check('503 was retried automatically after Retry-After and login succeeded', Date.now() - loginStart >= 1500, `${Date.now() - loginStart} ms`);

	// token storage
	const token = await tokenOf(page);
	check('token is 64 hex digits in sessionStorage', /^[0-9a-f]{64}$/.test(token ?? ''));
	check('nothing in localStorage', await page.evaluate(() => localStorage.length === 0));
	check('token not in the DOM or the URL', await page.evaluate((t) => !document.documentElement.outerHTML.includes(t) && !location.href.includes(t), token));

	// status bar
	await page.waitForFunction(() => document.querySelectorAll('#status dd')[0]?.textContent !== '–', { timeout: 15000 });
	const stat = await page.$$eval('#status .stat', (els) => Object.fromEntries(els.map((e) => [e.querySelector('dt').textContent, e.querySelector('dd').textContent])));
	console.log('status bar:', JSON.stringify(stat));
	check('status bar shows rates, totals and counters', /\/s$/.test(stat['Down rate']) && /\/s$/.test(stat['Up rate'])
		&& /\//.test(stat['Session down / up']) && /\//.test(stat['Total down / up']) && stat['Waiting clients'] !== '–');
	check('Kad indicator has text, not only colour', /Not connected|Connected/.test(stat.Kad));
	check('route is #/downloads with aria-current on the tab', await page.evaluate(() => location.hash === '#/downloads'
		&& document.querySelector('nav a[aria-current="page"]').textContent === 'Downloads'));
	check('focus moved to the view heading', await page.evaluate(() => document.activeElement?.tagName === 'H2'));
	check('aria-live=polite region exists', await page.$('[aria-live="polite"]') !== null);

	// downloads
	await page.waitForFunction(() => document.querySelectorAll('table.downloads tbody tr').length === 3, { timeout: 15000 });
	const rows = await page.$$eval('table.downloads tbody tr', (trs) => trs.map((tr) => ({
		name: tr.querySelector('.ellipsis').textContent, title: tr.querySelector('.ellipsis').title,
		pct: tr.querySelector('.bar-text').textContent, status: tr.children[4].textContent, toggle: tr.querySelector('.actions .btn').textContent,
	})));
	console.log('downloads:', JSON.stringify(rows.map((r) => [r.name.slice(0, 25), r.pct, r.status, r.toggle])));
	check('three downloads rendered', rows.length === 3);
	check('progress percent from completed_size/size', rows.find((r) => r.name.startsWith('half-done'))?.pct === '50%');
	check('paused item offers Resume', rows.find((r) => r.name.startsWith('just-started'))?.toggle === 'Resume');
	check('long names carry a title and CSS ellipsis', rows.some((r) => r.title.length > 150)
		&& await page.$eval('table.downloads .ellipsis', (e) => getComputedStyle(e).textOverflow === 'ellipsis'));
	await labelsOk(page, 'downloads');
	await noHorizontalScroll(page, 'downloads 1280');
	await shot(page, 'downloads-desktop');

	// pause / resume
	const rowSel = (name) => `table.downloads tr:has(.ellipsis[title^="${name}"])`;
	const pausedSel = rowSel('just-started-sample.mkv');
	await page.click(`${pausedSel} .actions .btn`);
	await page.waitForFunction((s) => document.querySelector(s)?.children[4].textContent !== 'paused', { timeout: 15000 }, pausedSel);
	check('resume changes the status', true);
	await waitText(page, '#notice', /Resumed: just-started/);
	check('action result announced in the live region', true);
	await page.click(`${pausedSel} .actions .btn`);
	await page.waitForFunction((s) => document.querySelector(s)?.children[4].textContent === 'paused', { timeout: 15000 }, pausedSel);
	check('pause changes the status back', true);

	// cancel with confirmation
	const longSel = rowSel('A very long file');
	await page.click(`${longSel} .btn.danger-outline`);
	await page.waitForSelector('dialog[open]');
	check('cancel asks for confirmation and mentions deleting partial data', /deletes the partial data/.test(await text(page, 'dialog[open]')));
	check('focus is inside the dialog (on Cancel)', await page.evaluate(() => document.activeElement?.closest('dialog') !== null && document.activeElement.textContent === 'Cancel'));
	await shot(page, 'cancel-dialog-desktop');
	await page.keyboard.press('Escape');
	await page.waitForFunction(() => !document.querySelector('dialog'));
	check('Escape closes the dialog without cancelling', await page.$(longSel) !== null);
	check('focus returns to the Cancel button of the row', await page.evaluate(() => document.activeElement?.textContent === 'Cancel' && document.activeElement.closest('tr') !== null));
	await page.click(`${longSel} .btn.danger-outline`);
	await page.waitForSelector('dialog[open]');
	await page.click('dialog[open] .btn:not(.danger)');
	await page.waitForFunction(() => !document.querySelector('dialog'));
	check('declining keeps the download', await page.$(longSel) !== null);
	await page.click(`${longSel} .btn.danger-outline`);
	await page.waitForSelector('dialog[open]');
	await page.click('dialog[open] .btn.danger');
	await page.waitForFunction((s) => !document.querySelector(s), { timeout: 15000 }, longSel);
	check('confirming cancels and removes the download', true);

	// truncation notice and empty state (faked answers)
	const json = (body) => async (request) => {
		await request.respond({ status: 200, contentType: 'application/json', body });
		return true;
	};
	overrides.set('GET /downloads', json(`{"total":250,"truncated":true,"downloads":[{"hash":"${'a'.repeat(32)}","name":"x.bin","size":10,"completed_size":10,"speed":0,"status":"completing","sources":0,"transferring_sources":0,"priority":"normal"}]}`));
	await waitText(page, '.notice-line', /Showing 1 of 250/, 8000);
	check('truncated notice shows the real total', true);
	overrides.set('GET /downloads', json('{"total":0,"truncated":false,"downloads":[]}'));
	await page.waitForSelector('.empty:not([hidden])', { timeout: 8000 });
	check('empty downloads state text', /No downloads/.test(await text(page, '.empty')));
	await shot(page, 'downloads-empty-desktop');
	overrides.delete('GET /downloads');

	// uploads
	await page.click('nav a[data-route=uploads]');
	await page.waitForFunction(() => location.hash === '#/uploads' && document.querySelector('h2')?.textContent === 'Uploads');
	await sleep(3500);
	const uploadText = await text(page, 'main');
	console.log('uploads:', uploadText.replace(/\s+/g, ' ').slice(0, 140));
	check('uploads view renders a count', /Active uploads: \d+/.test(uploadText));
	check('uploads list shows the uploading file', /shared-sample\.bin/.test(uploadText), uploadText.slice(0, 100));
	await shot(page, 'uploads-desktop');
	overrides.set('GET /uploads', json('{"uploads":[],"count":0,"truncated":false}'));
	await page.waitForSelector('.empty:not([hidden])', { timeout: 8000 });
	check('empty uploads state text', /Nobody is downloading/.test(await text(page, '.empty')));
	await shot(page, 'uploads-empty-desktop');
	overrides.delete('GET /uploads');

	// search
	await page.click('nav a[data-route=search]');
	await page.waitForSelector('#s-q');
	await labelsOk(page, 'search');
	await shot(page, 'search-empty-desktop');
	await page.type('#s-min', '5');
	await page.select('#s-min-unit', 'MB');
	await page.type('#s-max', '1');
	await page.select('#s-max-unit', 'KB');
	await page.type('#s-q', 'fixture');
	await page.click('form.search-form button[type=submit]');
	await waitText(page, '.form-error', /minimum size is larger/);
	check('min > max is rejected before any request', count(/POST \/search/, 0) === 0);
	await page.$eval('#s-max', (e) => { e.value = ''; });
	await page.select('#s-max-unit', 'GB');
	await page.type('#s-max', '4');
	await page.click('form.search-form button[type=submit]'); // Kad (default): the fixture has no Kad
	await waitText(page, '.form-error', /Kad/);
	check('409 on start shows the daemon message', true, await text(page, '.form-error'));
	await shot(page, 'search-error-desktop');
	await page.select('#s-network', 'local');
	await page.click('form.search-form button[type=submit]');
	await page.waitForFunction(() => document.querySelectorAll('table.results tbody tr').length >= 50 && /Search finished/.test(document.querySelector('.summary').textContent), { timeout: 30000 });
	check('results appear and the search finishes', true);
	check('summary shows the total', /120 found/.test(await text(page, '.summary')), await text(page, '.summary'));
	check('50 rows on the first page', await page.$$eval('table.results tbody tr', (r) => r.length) === 50);
	await page.$$eval('table.results tbody tr input[type=checkbox]', (b) => { b[0].click(); b[1].click(); });
	check('selection count on the button', (await page.$$eval('button', (bs) => bs.map((b) => b.textContent))).includes('Download selected (2)'));
	await shot(page, 'search-results-desktop');
	await page.evaluate(() => window.scrollTo(0, 99999));
	check('desktop: the status bar stays visible while scrolling', await page.$eval('#top', (e) => e.getBoundingClientRect().top === 0));
	await page.evaluate(() => window.scrollTo(0, 0));
	await clickButton(page, 'Load more');
	await page.waitForFunction(() => document.querySelectorAll('table.results tbody tr').length === 100, { timeout: 15000 });
	check('Load more appends the next page', true);
	check('selection kept across Load more', await page.$$eval('table.results tbody tr input:checked', (b) => b.length) === 2);
	await clickButton(page, 'Load more');
	await page.waitForFunction(() => document.querySelectorAll('table.results tbody tr').length === 120, { timeout: 15000 });
	await page.waitForFunction(() => [...document.querySelectorAll('button')].find((b) => b.textContent === 'Load more').hidden, { timeout: 5000 });
	check('Load more disappears on the last page (next_offset null)', true);
	await clickButton(page, 'Download selected');
	await page.waitForFunction(() => [...document.querySelectorAll('table.results td[data-label=Result]')].filter((c) => c.textContent === 'queued').length === 2, { timeout: 30000 });
	check('Download selected queues them with a per-row result', true);
	check('one POST /downloads per hash', count(/POST \/downloads$/, 0) === 2, String(count(/POST \/downloads$/, 0)));
	await page.$$eval('table.results tbody tr input[type=checkbox]', (b) => b[0].click()); // already queued: 409
	await clickButton(page, 'Download selected');
	await page.waitForFunction(() => document.querySelector('table.results td[data-label=Result]').textContent === 'already in queue', { timeout: 15000 });
	check('409 shows "already in queue"', true);
	await page.evaluate(async () => { await fetch('/search', { method: 'DELETE', headers: { Authorization: `Bearer ${sessionStorage.getItem('amule.token')}` } }); });
	await page.$$eval('table.results tbody tr input[type=checkbox]', (b) => b[5].click()); // the search is gone: 404
	await clickButton(page, 'Download selected');
	await page.waitForFunction(() => /not found/.test(document.querySelectorAll('table.results td[data-label=Result]')[5].textContent), { timeout: 15000 });
	check('404 shows "not found"', true);
	await shot(page, 'search-outcomes-desktop');
	await clickButton(page, 'Stop and clear');
	await page.waitForFunction(() => document.querySelectorAll('table.results tbody tr').length === 0, { timeout: 10000 });
	check('Stop and clear empties the results', true);
	const saved = await page.evaluate(() => JSON.parse(sessionStorage.getItem('amule.search')));
	check('last search form persisted in sessionStorage without the token', saved.q === 'fixture' && saved.network === 'local' && !JSON.stringify(saved).includes(token));

	// reload keeps the session and the form; the two queued results are in Downloads
	await page.reload({ waitUntil: 'networkidle0' });
	check('reload keeps the session (token in sessionStorage)', await page.$('#top:not([hidden])') !== null);
	check('reload restores the search form', await page.$eval('#s-q', (e) => e.value) === 'fixture');
	await page.click('nav a[data-route=downloads]');
	await page.waitForFunction(() => document.querySelectorAll('table.downloads tbody tr').length >= 4, { timeout: 15000 });
	check('queued results appear in Downloads', true);

	// keyboard
	await page.focus('nav a[data-route=downloads]');
	const order = [];
	for (let i = 0; i < 6; i++) {
		await page.keyboard.press('Tab');
		order.push(await page.evaluate(() => `${document.activeElement.tagName}:${(document.activeElement.textContent || document.activeElement.getAttribute('aria-label') || '').trim().slice(0, 14)}`));
	}
	console.log('tab order after the Downloads tab:', order.join(' > '));
	check('Tab order: nav links, Log out, then the view controls', order[0] === 'A:Uploads' && order[1] === 'A:Search' && order[2] === 'BUTTON:Log out' && /^BUTTON:(Pause|Resume)/.test(order[3]), order.join(' > '));
	await page.focus('nav a[data-route=uploads]');
	await page.keyboard.press('Enter');
	await page.waitForFunction(() => location.hash === '#/uploads');
	check('Enter on a tab link changes the view', true);

	// ---- request cadence and visibility ----
	const cadence = {};
	const measure = async (view, ms) => {
		await page.click(`nav a[data-route=${view}]`);
		await page.waitForFunction((v) => location.hash === `#/${v}`, {}, view);
		await sleep(1500); // let the first burst pass
		const t0 = Date.now();
		await sleep(ms);
		const t1 = Date.now();
		cadence[view] = {
			seconds: (t1 - t0) / 1000,
			stats: count(/GET \/stats/, t0, t1), downloads: count(/GET \/downloads/, t0, t1),
			uploads: count(/GET \/uploads/, t0, t1), search: count(/GET \/search/, t0, t1),
		};
	};
	for (const v of ['downloads', 'uploads', 'search']) {
		await measure(v, quick ? 8000 : 20000);
	}
	console.log('cadence (requests per window):', JSON.stringify(cadence));
	const near = (n, s, every) => Math.abs(n - s / every) <= 1.5;
	const c = cadence;
	check('Downloads view: /stats and /downloads every 3 s, nothing else', near(c.downloads.stats, c.downloads.seconds, 3)
		&& near(c.downloads.downloads, c.downloads.seconds, 3) && c.downloads.uploads === 0 && c.downloads.search === 0, JSON.stringify(c.downloads));
	check('Uploads view: /stats and /uploads every 3 s, nothing else', near(c.uploads.stats, c.uploads.seconds, 3)
		&& near(c.uploads.uploads, c.uploads.seconds, 3) && c.uploads.downloads === 0 && c.uploads.search === 0, JSON.stringify(c.uploads));
	check('Search view, no search running: only /stats polls', near(c.search.stats, c.search.seconds, 3)
		&& c.search.search <= 1 && c.search.downloads === 0 && c.search.uploads === 0, JSON.stringify(c.search));

	// a running search polls every 2 s (faked running state)
	overrides.set('GET /search', json(`{"search_id":9,"state":"running","query":"fixture","network":"local","progress":40,"total":3,"offset":0,"limit":50,"results":[{"hash":"${'b'.repeat(32)}","name":"running.bin","size":5,"sources":1,"complete_sources":0}],"next_offset":null}`));
	await page.evaluate(() => { location.hash = '#/downloads'; });
	await page.evaluate(() => { location.hash = '#/search'; });
	await waitText(page, '.summary', /Searching/, 10000);
	await shot(page, 'search-running-desktop');
	await sleep(1000);
	const s0 = Date.now();
	await sleep(quick ? 6000 : 10000);
	const s1 = Date.now();
	const running = count(/GET \/search/, s0, s1);
	check('running search polls /search every 2 s', Math.abs(running - (s1 - s0) / 2000) <= 1.5, `${running} in ${(s1 - s0) / 1000} s`);
	check('progress shown while running', await page.$eval('progress[aria-label="Search progress"]', (p) => !p.hidden && p.value === 40));
	overrides.delete('GET /search');
	await page.waitForFunction(() => !/Searching/.test(document.querySelector('.summary').textContent), { timeout: 8000 });
	const sIdle = Date.now();
	await sleep(7000);
	check('polling /search stops once the search is not running', count(/GET \/search/, sIdle) === 0, String(count(/GET \/search/, sIdle)));

	// hidden tab: no requests at all; visible again: immediate refresh
	await page.evaluate(() => { location.hash = '#/downloads'; });
	await sleep(1500);
	await setHidden(page, true);
	await sleep(500);
	const h0 = Date.now();
	await sleep(quick ? 8000 : 12000);
	const hiddenCount = log.filter((r) => r.t >= h0).length;
	check('no request is made while the tab is hidden', hiddenCount === 0, `${hiddenCount} requests`);
	const v0 = Date.now();
	await setHidden(page, false);
	await sleep(700);
	check('becoming visible refreshes at once', count(/GET \/stats/, v0) >= 1 && count(/GET \/downloads/, v0) >= 1);

	// slow answers never overlap
	overrides.set('GET /stats', async () => {
		await sleep(4500);
		return false;
	});
	await sleep(14000);
	overrides.delete('GET /stats');
	check('never more than one request in flight per endpoint', [...maxInflight.values()].every((n) => n <= 1), JSON.stringify([...maxInflight]));

	// connection lost banner, exponential backoff, recovery (API blocked in the browser)
	const block = async (request) => {
		await request.abort('connectionrefused');
		return true;
	};
	overrides.set('GET /stats', block);
	overrides.set('GET /downloads', block);
	const b0 = Date.now();
	await page.waitForSelector('#conn:not([hidden])', { timeout: 15000 });
	check('connection lost banner appears', /Connection lost, retrying/.test(await text(page, '#conn')));
	await shot(page, 'offline-banner-desktop');
	await sleep(45000);
	const attempts = log.filter((r) => r.path === '/stats' && r.t >= b0).map((r) => r.t);
	const gaps = attempts.slice(1).map((t, i) => Math.round((t - attempts[i]) / 1000));
	console.log('backoff gaps (s) between /stats attempts:', gaps.join(', '));
	check('backoff grows 6, 12, 24 s and stays at most 30 s', gaps.length >= 3 && gaps[1] > gaps[0] && gaps[2] > gaps[1] && gaps.every((g) => g <= 31), gaps.join(','));
	overrides.clear();
	await page.waitForSelector('#conn[hidden]', { timeout: 40000 });
	check('banner clears when the connection returns', true);

	// 401 -> login view with a clear message (faked on /stats)
	overrides.set('GET /stats', async (request) => {
		await request.respond({ status: 401, contentType: 'application/json', body: '{"error":"unauthorized"}' });
		return true;
	});
	await page.waitForSelector('form.login', { timeout: 10000 });
	overrides.clear();
	check('401 returns to the login view', true);
	check('"Session expired, please log in again." is shown', /Session expired, please log in again/.test(await text(page, '.form-error')));
	check('token cleared on 401', (await tokenOf(page)) === null);
	await shot(page, 'session-expired-desktop');

	// the real daemon is killed and restarted
	await login(page);
	await page.waitForSelector('#top:not([hidden])', { timeout: 30000 });
	const stopped = fixtureWait('STOPPED');
	fixture.stdin.write('stop\n');
	await stopped;
	await page.waitForSelector('#conn:not([hidden])', { timeout: 30000 });
	check('killing the daemon shows the connection banner', /Connection lost/.test(await text(page, '#conn')));
	await shot(page, 'daemon-down-desktop');
	const restarted = fixtureWait('READY');
	fixture.stdin.write('start\n');
	await restarted;
	await page.waitForSelector('form.login', { timeout: 60000 });
	check('after a daemon restart the old token is refused and login is shown', /Session expired/.test(await text(page, '.form-error')));
	await login(page);
	await page.waitForSelector('#top:not([hidden])', { timeout: 30000 });
	check('login works again after the restart', true);

	// logout stops everything
	await page.click('#logout');
	await page.waitForSelector('form.login');
	check('Logout shows the login view and clears the token', (await tokenOf(page)) === null);
	const l0 = Date.now();
	await sleep(7000);
	check('no polling after logout', count(/./, l0) === 0, String(count(/./, l0)));
	check('focus on the password field after logout', await page.evaluate(() => document.activeElement?.id === 'password'));

	// dark scheme and tablet width
	await page.emulateMediaFeatures([{ name: 'prefers-color-scheme', value: 'dark' }]);
	await shot(page, 'login-dark-desktop');
	await login(page);
	await page.waitForSelector('table.downloads tbody tr', { timeout: 30000 });
	await shot(page, 'downloads-dark-desktop');
	await page.emulateMediaFeatures([{ name: 'prefers-color-scheme', value: 'light' }]);
	await page.setViewport({ width: 768, height: 1024 });
	await sleep(500);
	await noHorizontalScroll(page, 'downloads 768');
	await shot(page, 'downloads-tablet');
	await page.evaluate(() => { location.hash = '#/search'; });
	await sleep(500);
	await noHorizontalScroll(page, 'search 768');
	await page.close();
	await context.close();

	// ======== http warning (non-loopback host name) ========
	context = await browser.createBrowserContext();
	page = await newPage(context, desktop);
	await page.goto(`${ALIAS}/`, { waitUntil: 'networkidle0' });
	check('plain http from a non-loopback host shows the warning banner', await page.$eval('#http-warning', (e) => !e.hidden && /unencrypted/.test(e.textContent)));
	await shot(page, 'http-warning-desktop');
	await page.close();
	await context.close();

	// ======== phone ========
	context = await browser.createBrowserContext();
	page = await newPage(context, phone, { mobile: true });
	await page.goto(`${BASE}/`, { waitUntil: 'networkidle0' });
	check('viewport meta present', await page.$eval('meta[name=viewport]', (m) => /width=device-width/.test(m.content)));
	await noHorizontalScroll(page, 'login 390');
	await touchTargets(page, 'login 390');
	await shot(page, 'login-phone');
	await login(page);
	await page.waitForFunction(() => document.querySelectorAll('table.downloads tbody tr').length >= 3, { timeout: 30000 });
	await sleep(1500);
	await noHorizontalScroll(page, 'downloads 390');
	await touchTargets(page, 'downloads 390');
	check('tables stack as cards under 640px', await page.$eval('table.downloads tbody tr', (tr) => getComputedStyle(tr).display === 'block'));
	await shot(page, 'downloads-phone');
	await page.click('nav a[data-route=uploads]');
	await sleep(3500);
	await noHorizontalScroll(page, 'uploads 390');
	await shot(page, 'uploads-phone');
	await page.click('nav a[data-route=search]');
	await page.waitForSelector('#s-q');
	await noHorizontalScroll(page, 'search form 390');
	await touchTargets(page, 'search form 390');
	await shot(page, 'search-phone');
	await page.type('#s-q', 'fixture');
	await page.select('#s-network', 'global');
	await page.click('form.search-form button[type=submit]');
	await page.waitForFunction(() => document.querySelectorAll('table.results tbody tr').length >= 50, { timeout: 30000 });
	await sleep(500);
	await noHorizontalScroll(page, 'search results 390');
	await touchTargets(page, 'search results 390');
	await page.$$eval('table.results tbody tr input[type=checkbox]', (b) => { b[2].click(); });
	await page.$eval('.summary', (e) => e.scrollIntoView());
	await shot(page, 'search-results-phone');
	await page.emulateMediaFeatures([{ name: 'prefers-color-scheme', value: 'dark' }]);
	await page.$eval('.summary', (e) => e.scrollIntoView());
	await shot(page, 'search-results-dark-phone');
	await page.evaluate(() => { location.hash = '#/downloads'; });
	await sleep(1500);
	await shot(page, 'downloads-dark-phone');
	await page.emulateMediaFeatures([{ name: 'prefers-color-scheme', value: 'light' }]);
	await page.click('table.downloads tbody tr .btn.danger-outline');
	await page.waitForSelector('dialog[open]');
	await shot(page, 'cancel-dialog-phone');
	await page.keyboard.press('Escape');
	await page.close();
	await context.close();

	check('no console errors, uncaught exceptions or CSP violations', consoleErrors.length === 0, consoleErrors.slice(0, 4).join(' | '));
	check('no blocked or failed static resources', otherFailures.length === 0, otherFailures.slice(0, 4).join(' | '));
	await finish();
} catch (error) {
	console.error(error);
	try {
		const open = (await handle.browser.pages()).at(-1);
		await shot(open, 'failure');
		console.error('page text:', (await open.evaluate(() => document.body.innerText)).slice(0, 600));
	} catch (inner) {
		// best effort
	}
	check('script completed without throwing', false, String(error?.message ?? error));
	await finish(1);
}
