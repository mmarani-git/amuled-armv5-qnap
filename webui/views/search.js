// The search view: start a search, follow its results, download the selected ones.
import { el, reconcile, setLongText, setText } from '../dom.js';
import { formatBytes, parseCount, parseSize } from '../format.js';

const PAGE = 50;
const FORM_KEY = 'amule.search';
const NETWORKS = [['kad', 'Kad (default)'], ['global', 'eD2k global'], ['local', 'eD2k local server']];
const TYPES = [['any', 'Any'], ['audio', 'Audio'], ['video', 'Video'], ['image', 'Image'], ['document', 'Document'],
	['program', 'Program'], ['archive', 'Archive'], ['cdimage', 'CD image']];
const DEFAULT_FORM = { q: '', network: 'kad', type: 'any', min: '', minUnit: 'MB', max: '', maxUnit: 'MB', sources: '' };

// Survives switching views; cleared on logout.
const state = blankState();
let active = null;

function blankState() {
	return {
		searchId: null, status: 'idle', query: '', network: '', total: 0, progress: 0,
		results: [], next: null, selected: new Set(), outcomes: new Map(), adding: false,
	};
}

export function reset() {
	Object.assign(state, blankState());
	active = null;
}

function loadForm() {
	try {
		const saved = JSON.parse(sessionStorage.getItem(FORM_KEY));
		if (saved && typeof saved === 'object') {
			return Object.fromEntries(Object.keys(DEFAULT_FORM).map((k) => [k, typeof saved[k] === 'string' ? saved[k] : DEFAULT_FORM[k]]));
		}
	} catch (error) {
		// ignore a damaged value
	}
	return { ...DEFAULT_FORM };
}

function saveForm(values) {
	try {
		sessionStorage.setItem(FORM_KEY, JSON.stringify(values));
	} catch (error) {
		// storage may be unavailable
	}
}

function applyPage(page, loadingMore) {
	if (page.search_id !== state.searchId && page.state !== 'none') {
		state.results = [];
		state.selected.clear();
		state.outcomes.clear();
	}
	state.searchId = page.search_id;
	state.status = page.state === 'none' && state.status === 'idle' ? 'idle' : page.state;
	state.query = page.query ?? state.query;
	state.network = page.network ?? '';
	state.total = page.total ?? 0;
	state.progress = page.progress ?? 0;
	if (page.offset <= state.results.length) {
		const beyond = state.results.length > page.offset + page.results.length;
		page.results.forEach((r, i) => {
			state.results[page.offset + i] = r;
		});
		if (loadingMore || !beyond) {
			state.next = page.next_offset;
		}
	}
}

function option([value, label]) {
	return el('option', { value, text: label });
}

export function mount(root, ctx) {
	const rows = new Map();
	const saved = loadForm();
	const field = (id, label, control) => el('div', { class: 'field' }, el('label', { for: id, text: label }), control);
	const q = el('input', { id: 's-q', name: 'q', type: 'text', maxlength: 255, required: true, autocomplete: 'off' });
	const network = el('select', { id: 's-network' }, ...NETWORKS.map(option));
	const type = el('select', { id: 's-type' }, ...TYPES.map(option));
	const units = () => ['KB', 'MB', 'GB'].map((u) => el('option', { value: u, text: u }));
	const min = el('input', { id: 's-min', type: 'text', inputmode: 'decimal', autocomplete: 'off' });
	const minUnit = el('select', { id: 's-min-unit', 'aria-label': 'Minimum size unit' }, ...units());
	const max = el('input', { id: 's-max', type: 'text', inputmode: 'decimal', autocomplete: 'off' });
	const maxUnit = el('select', { id: 's-max-unit', 'aria-label': 'Maximum size unit' }, ...units());
	const sources = el('input', { id: 's-sources', type: 'text', inputmode: 'numeric', autocomplete: 'off' });
	const start = el('button', { type: 'submit', class: 'btn primary', text: 'Start search' });
	const clear = el('button', { type: 'button', class: 'btn', text: 'Stop and clear' });
	const formError = el('p', { class: 'form-error', role: 'alert' });
	const controls = { q, network, type, min, minUnit, max, maxUnit, sources };
	for (const [key, node] of Object.entries(controls)) {
		node.value = saved[key];
	}
	const form = el('form', { class: 'card search-form', novalidate: true },
		field('s-q', 'Search for', q),
		el('div', { class: 'row' }, field('s-network', 'Network', network), field('s-type', 'Type', type)),
		el('div', { class: 'row' },
			field('s-min', 'Minimum size', el('div', { class: 'pair' }, min, minUnit)),
			field('s-max', 'Maximum size', el('div', { class: 'pair' }, max, maxUnit)),
			field('s-sources', 'Minimum sources', sources)),
		el('div', { class: 'actions' }, start, clear), formError);

	const summary = el('p', { class: 'summary', role: 'status' });
	const bar = el('progress', { max: 100, value: 0, 'aria-label': 'Search progress', hidden: true });
	const empty = el('p', { class: 'empty', hidden: true, text: 'No results. Try other words or another network.' });
	const all = el('input', { type: 'checkbox', 'aria-label': 'Select all loaded results' });
	const tbody = el('tbody');
	const table = el('table', { class: 'grid results' },
		el('caption', { class: 'sr-only', text: 'Search results' }),
		el('thead', {}, el('tr', {}, el('th', { scope: 'col', class: 'check' }, el('label', { class: 'hit' }, all)),
			...['Name', 'Size', 'Sources', 'Complete sources', 'Result'].map((h) => el('th', { scope: 'col', text: h })))),
		tbody);
	const wrap = el('div', { class: 'table-wrap', hidden: true }, table);
	const download = el('button', { type: 'button', class: 'btn primary', text: 'Download selected' });
	const more = el('button', { type: 'button', class: 'btn', text: 'Load more' });
	const footer = el('div', { class: 'actions', hidden: true }, download, more);
	root.replaceChildren(el('h2', { text: 'Search', tabindex: '-1' }), form, summary, bar, empty, wrap, footer);

	function formValues() {
		return Object.fromEntries(Object.entries(controls).map(([k, node]) => [k, node.value]));
	}
	form.addEventListener('input', () => saveForm(formValues()));
	form.addEventListener('change', () => saveForm(formValues()));

	function createRow() {
		const box = el('input', { type: 'checkbox' });
		const name = el('span', { class: 'ellipsis' });
		const row = el('tr', {}, el('td', { class: 'check' }, el('label', { class: 'hit' }, box)), el('td', { class: 'name', 'data-label': 'Name' }, name));
		const parts = { box, name, size: el('td', { 'data-label': 'Size' }), sources: el('td', { 'data-label': 'Sources' }),
			complete: el('td', { 'data-label': 'Complete sources' }), result: el('td', { 'data-label': 'Result' }) };
		row.parts = parts;
		row.append(parts.size, parts.sources, parts.complete, parts.result);
		box.addEventListener('change', () => {
			if (box.checked) {
				state.selected.add(row.item.hash);
			} else {
				state.selected.delete(row.item.hash);
			}
			renderControls();
		});
		return row;
	}

	function updateRow(row, item) {
		row.item = item;
		const p = row.parts;
		setLongText(p.name, item.name);
		p.box.setAttribute('aria-label', `Select ${item.name}`);
		p.box.checked = state.selected.has(item.hash);
		setText(p.size, formatBytes(item.size));
		setText(p.sources, String(item.sources));
		setText(p.complete, String(item.complete_sources));
		setText(p.result, state.outcomes.get(item.hash) ?? '');
	}

	function renderControls() {
		const n = state.selected.size;
		download.disabled = n === 0 || state.adding;
		setText(download, n ? `Download selected (${n})` : 'Download selected');
		more.disabled = state.adding;
		more.hidden = state.next === null;
		all.checked = state.results.length > 0 && n >= state.results.length;
		clear.disabled = state.status === 'idle';
	}

	function render() {
		reconcile(tbody, state.results, (r) => r.hash, createRow, updateRow, rows);
		const has = state.results.length > 0;
		wrap.hidden = !has;
		footer.hidden = !has;
		const quoted = state.query ? ` for "${state.query}"` : '';
		const texts = {
			running: `Searching${quoted}: ${state.total} found so far`,
			done: `Search finished${quoted}: ${state.total} found`,
			failed: 'The search failed or was closed elsewhere.',
			none: 'The daemon no longer holds this search.',
		};
		setText(summary, texts[state.status] ?? '');
		bar.hidden = !(state.status === 'running' && state.progress > 0);
		bar.value = state.progress;
		empty.hidden = !(state.status === 'done' && !has);
		renderControls();
	}

	async function poll() {
		const page = await ctx.api.searchPage(0, PAGE);
		applyPage(page, false);
		if (state.status !== 'running') {
			poller.stop();
		}
		render();
	}
	const poller = ctx.poll('search', poll, 2000);
	active = { render };
	render();

	form.addEventListener('submit', async (event) => {
		event.preventDefault();
		formError.textContent = '';
		const query = q.value.trim();
		const minSize = parseSize(min.value, minUnit.value);
		const maxSize = parseSize(max.value, maxUnit.value);
		const minSources = parseCount(sources.value);
		let problem = '';
		let focus = null;
		if (query === '') {
			[problem, focus] = ['Enter something to search for.', q];
		} else if (new TextEncoder().encode(query).length > 255) {
			[problem, focus] = ['The search text is too long (255 bytes at most).', q];
		} else if (minSize.error) {
			[problem, focus] = [`Minimum size: ${minSize.error}`, min];
		} else if (maxSize.error) {
			[problem, focus] = [`Maximum size: ${maxSize.error}`, max];
		} else if (minSize.bytes !== undefined && maxSize.bytes !== undefined && minSize.bytes > maxSize.bytes) {
			[problem, focus] = ['The minimum size is larger than the maximum size.', min];
		} else if (minSources.error) {
			[problem, focus] = [`Minimum sources: ${minSources.error}`, sources];
		}
		if (problem) {
			formError.textContent = problem;
			focus.focus();
			return;
		}
		const body = { q: query, network: network.value, type: type.value };
		if (minSize.bytes !== undefined) {
			body.min_size = minSize.bytes;
		}
		if (maxSize.bytes !== undefined) {
			body.max_size = maxSize.bytes;
		}
		if (minSources.value !== undefined) {
			body.min_sources = minSources.value;
		}
		saveForm(formValues());
		start.disabled = true;
		try {
			await ctx.api.startSearch(body);
		} catch (error) {
			if (error.kind !== 'unauthorized') {
				formError.textContent = error.status === 409 || error.status === 400
					? error.message : `Could not start the search: ${error.message}`;
			}
			start.disabled = false;
			return;
		}
		start.disabled = false;
		Object.assign(state, blankState(), { status: 'running', query });
		render();
		poller.stop();
		poller.start();
	});

	clear.addEventListener('click', async () => {
		poller.stop();
		try {
			await ctx.api.stopSearch();
		} catch (error) {
			if (error.kind !== 'unauthorized') {
				ctx.notice(`Could not stop the search: ${error.message}`, true);
			}
			return;
		}
		Object.assign(state, blankState());
		render();
		ctx.notice('Search cleared.');
	});

	all.addEventListener('change', () => {
		for (const r of state.results) {
			if (all.checked) {
				state.selected.add(r.hash);
			} else {
				state.selected.delete(r.hash);
			}
		}
		render();
	});

	more.addEventListener('click', async () => {
		if (state.next === null) {
			return;
		}
		more.disabled = true;
		try {
			applyPage(await ctx.api.searchPage(state.next, PAGE), true);
		} catch (error) {
			if (error.kind !== 'unauthorized') {
				ctx.notice(`Could not load more results: ${error.message}`, true);
			}
		}
		render();
	});

	download.addEventListener('click', async () => {
		const hashes = [...state.selected];
		const counts = { queued: 0, already: 0, failed: 0 };
		state.adding = true;
		renderControls();
		for (const hash of hashes) {
			state.outcomes.set(hash, 'adding…');
			active?.render();
			try {
				await ctx.api.addDownload(hash);
				state.outcomes.set(hash, 'queued');
				state.selected.delete(hash);
				counts.queued++;
			} catch (error) {
				if (error.kind === 'unauthorized') {
					break;
				}
				if (error.status === 409) {
					state.outcomes.set(hash, 'already in queue');
					state.selected.delete(hash);
					counts.already++;
				} else {
					state.outcomes.set(hash, error.status === 404 ? 'not found (search closed)' : `error: ${error.message}`);
					counts.failed++;
				}
			}
		}
		state.adding = false;
		active?.render();
		ctx.notice(`Download selected: ${counts.queued} queued, ${counts.already} already in queue, ${counts.failed} failed.`, counts.failed > 0);
	});

	poller.start();

	return {
		unmount() {
			poller.stop();
			active = null;
		},
	};
}
