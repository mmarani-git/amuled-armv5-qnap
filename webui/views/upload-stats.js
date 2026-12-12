// The upload stats view: all-time upload statistics of the shared files, calculated on demand by
// the daemon. Results are loaded once and recalculated only on demand.
import { el, setText } from '../dom.js';
import { formatRatio, formatSize2, formatUtc } from '../format.js';
import { DEFAULT_SORT, SORT_FIELDS, sortFiles } from '../upload-stats-sort.js';

const FIELDS = [
	{ key: 'name', icon: '▤', label: 'File name', value: (f) => String(f.name ?? '') },
	{ key: 'size', icon: '▤', label: 'File size', value: (f) => formatSize2(f.size) },
	{ key: 'uploaded', icon: '↑', label: 'Uploaded', value: (f) => formatSize2(f.uploaded) },
	{ key: 'requests', icon: '⇄', label: 'Requests', value: (f) => String(f.requests ?? '–') },
	{ key: 'ratio', icon: '%', label: 'Ratio', value: (f) => formatRatio(f.uploaded, f.size) },
	{ key: 'accepted', icon: '✓', label: 'Accepted', value: (f) => String(f.accepted ?? '–') },
	{ key: 'last_uploaded_utc', icon: '◷', label: 'Last upload (UTC)', value: (f) => formatUtc(f.last_uploaded_utc) },
	{ key: 'shared_since_utc', icon: '▣', label: 'Shared since (UTC)', value: (f) => formatUtc(f.shared_since_utc) },
];

let nextId = 0;

function card(file, sortKey) {
	const grid = el('dl', { class: 'ustat-grid' });
	const selected = FIELDS.find((field) => field.key === sortKey);
	for (const field of [selected, ...FIELDS.filter((field) => field !== selected && field.key !== 'name')]) {
		grid.append(el('div', { class: field === selected ? 'ustat-sort-field' : '' },
			el('dt', {}, el('span', { class: 'ustat-icon', 'aria-hidden': 'true', text: field.icon }), field.label),
			el('dd', { text: field.value(file) })));
	}
	return el('li', { class: 'ustat-card' },
		el('h4', { class: 'ustat-name', text: String(file.name ?? '') }),
		grid);
}

export function mount(root, ctx) {
	let result = null; // { started_utc, files }
	let sort = { ...DEFAULT_SORT };
	let busy = true;
	let calculating = false;
	let active = true;
	const id = ++nextId;

	const calculate = el('button', { type: 'button', class: 'btn primary', text: 'Calculate upload stats' });
	const spinner = el('span', { class: 'ustat-progress', role: 'status', hidden: true },
		el('span', { class: 'spinner', 'aria-hidden': 'true' }), el('span', { text: 'Calculating upload stats…' }));
	const when = el('p', { class: 'summary', text: 'Loading…' });
	const empty = el('p', { class: 'empty', hidden: true });

	const title = el('h3', { class: 'ustat-title', text: 'Shared files' });
	const sortButton = el('button', {
		type: 'button', class: 'btn ustat-sort-button', 'aria-expanded': 'false', 'aria-controls': `ustat-sort-${id}`,
	}, el('span', { 'aria-hidden': 'true', text: '⇅ ' }), 'Sort');
	const fieldGroup = el('fieldset', {}, el('legend', { text: 'Sort by' }));
	for (const field of SORT_FIELDS) {
		fieldGroup.append(el('label', { class: 'ustat-option' },
			el('input', { type: 'radio', name: `ustat-key-${id}`, value: field.key, checked: field.key === sort.key }),
			field.label));
	}
	const dirGroup = el('fieldset', {}, el('legend', { text: 'Order' }));
	for (const [value, label] of [['asc', 'Ascending (ASC)'], ['desc', 'Descending (DESC)']]) {
		dirGroup.append(el('label', { class: 'ustat-option' },
			el('input', { type: 'radio', name: `ustat-dir-${id}`, value, checked: value === sort.dir }),
			label));
	}
	const sortMenu = el('div', { class: 'ustat-sort-menu', id: `ustat-sort-${id}`, hidden: true }, fieldGroup, dirGroup);
	const list = el('ul', { class: 'ustat-list', 'aria-label': 'Upload stats per file' });
	const panel = el('section', { class: 'card ustat-panel', hidden: true },
		el('div', { class: 'ustat-head' }, title, el('div', { class: 'ustat-sort' }, sortButton, sortMenu)),
		list);

	root.replaceChildren(el('h2', { text: 'Upload stats', tabindex: '-1' }),
		el('div', { class: 'actions ustat-actions' }, calculate, spinner), when, empty, panel);

	function setSortMenu(open) {
		sortMenu.hidden = !open;
		sortButton.setAttribute('aria-expanded', String(open));
	}

	function renderList() {
		const files = result ? sortFiles(result.files, sort) : [];
		setText(title, `Shared files (${files.length})`);
		const fragment = document.createDocumentFragment();
		for (const file of files) {
			fragment.append(card(file, sort.key));
		}
		list.replaceChildren(fragment);
		panel.hidden = !result || files.length === 0;
	}

	function render() {
		calculate.disabled = busy;
		spinner.hidden = !calculating;
		setText(when, result ? `Last calculation started ${formatUtc(result.started_utc)} UTC.` : '');
		when.hidden = !result;
		if (busy && !result) {
			empty.hidden = true;
		} else if (!result) {
			empty.hidden = false;
			setText(empty, 'No upload stats yet. Click “Calculate upload stats” to calculate them.');
		} else if (result && result.files.length === 0) {
			empty.hidden = false;
			setText(empty, 'None of the shared files has been uploaded yet.');
		} else {
			empty.hidden = true;
		}
	}

	async function loadResult(allowMissing = false) {
		try {
			const data = await ctx.api.uploadStats();
			if (!active) {
				return false;
			}
			result = { started_utc: data.started_utc, files: Array.isArray(data.files) ? data.files : [] };
			renderList();
			render();
			return true;
		} catch (error) {
			if (active && !(allowMissing && error.status === 404) && error.kind !== 'aborted' && error.kind !== 'unauthorized') {
				ctx.notice(`Cannot load the upload stats: ${error.message}`, true);
			}
			return false;
		}
	}

	async function calculateStats() {
		busy = true;
		calculating = true;
		render();
		try {
			await ctx.api.startUploadStats();
			if (await loadResult() && active) {
				ctx.notice('Upload stats calculated.');
			}
		} catch (error) {
			if (active && error.kind !== 'aborted' && error.kind !== 'unauthorized') {
				ctx.notice(error.message, true);
			}
		} finally {
			busy = false;
			calculating = false;
			if (active) {
				render();
			}
		}
	}

	calculate.addEventListener('click', calculateStats);
	sortButton.addEventListener('click', () => setSortMenu(sortMenu.hidden));
	sortMenu.addEventListener('change', (event) => {
		const input = event.target;
		if (input.name === `ustat-key-${id}`) {
			sort = { ...sort, key: input.value };
		} else if (input.name === `ustat-dir-${id}`) {
			sort = { ...sort, dir: input.value };
		}
		renderList();
	});
	sortMenu.addEventListener('keydown', (event) => {
		if (event.key === 'Escape') {
			setSortMenu(false);
			sortButton.focus();
		}
	});
	const onDocumentClick = (event) => {
		if (!sortMenu.hidden && !sortMenu.contains(event.target) && !sortButton.contains(event.target)) {
			setSortMenu(false);
		}
	};
	document.addEventListener('click', onDocumentClick);

	render();
	loadResult(true).finally(() => {
		busy = false;
		if (active) {
			render();
		}
	});

	return {
		unmount() {
			active = false;
			document.removeEventListener('click', onDocumentClick);
		},
	};
}
