// The upload stats view: all-time upload statistics of the shared files, calculated on demand by
// the daemon. Nothing refreshes by itself except the status, every 3 s while a calculation runs.
import { confirmDialog, el, setText } from '../dom.js';
import { formatRatio, formatSize2, formatUtc } from '../format.js';
import { DEFAULT_SORT, SORT_FIELDS, sortFiles } from '../upload-stats-sort.js';

const IN_PROGRESS = 'IN PROGRESS';
const DONE = 'DONE';

const FIELDS = [
	{ icon: '↑', label: 'Uploaded', value: (f) => formatSize2(f.uploaded) },
	{ icon: '⇄', label: 'Requests', value: (f) => String(f.requests ?? '–') },
	{ icon: '%', label: 'Ratio', value: (f) => formatRatio(f.uploaded, f.size) },
	{ icon: '✓', label: 'Accepted', value: (f) => String(f.accepted ?? '–') },
	{ icon: '◷', label: 'Last upload (UTC)', value: (f) => formatUtc(f.last_uploaded_utc) },
	{ icon: '▣', label: 'Shared since (UTC)', value: (f) => formatUtc(f.shared_since_utc) },
];

let nextId = 0;

function card(file) {
	const grid = el('dl', { class: 'ustat-grid' });
	for (const field of FIELDS) {
		grid.append(el('div', {},
			el('dt', {}, el('span', { class: 'ustat-icon', 'aria-hidden': 'true', text: field.icon }), field.label),
			el('dd', { text: field.value(file) })));
	}
	return el('li', { class: 'ustat-card' },
		el('h4', { class: 'ustat-name', text: String(file.name ?? '') }),
		el('p', { class: 'ustat-size', text: formatSize2(file.size) }),
		grid);
}

export function mount(root, ctx) {
	let status = null;
	let result = null; // { started_utc, files }
	let loading = null; // started_utc being fetched
	let sawRunning = false;
	let sort = { ...DEFAULT_SORT };
	let busy = false;
	const id = ++nextId;

	const calculate = el('button', { type: 'button', class: 'btn primary', text: 'Calculate upload stats' });
	const cancel = el('button', { type: 'button', class: 'btn danger-outline', text: 'Cancel', hidden: true });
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
		el('div', { class: 'actions ustat-actions' }, calculate, cancel, spinner), when, empty, panel);

	function setSortMenu(open) {
		sortMenu.hidden = !open;
		sortButton.setAttribute('aria-expanded', String(open));
	}

	function renderList() {
		const files = result ? sortFiles(result.files, sort) : [];
		setText(title, `Shared files (${files.length})`);
		const fragment = document.createDocumentFragment();
		for (const file of files) {
			fragment.append(card(file));
		}
		list.replaceChildren(fragment);
		panel.hidden = !result || files.length === 0;
	}

	function render() {
		const state = status?.status;
		const running = state === IN_PROGRESS;
		calculate.disabled = busy || running || !status;
		cancel.hidden = !(running || state === DONE);
		cancel.disabled = busy;
		spinner.hidden = !running;
		const lines = [];
		if (running) {
			lines.push(`Calculation started ${formatUtc(status.started_utc)} UTC.`);
		}
		if (result) {
			lines.push(`Last calculation started ${formatUtc(result.started_utc)} UTC.`);
		}
		setText(when, lines.join(' '));
		when.hidden = lines.length === 0;
		if (!status) {
			empty.hidden = true;
		} else if (!result && !running) {
			empty.hidden = false;
			setText(empty, 'No upload stats yet. Click “Calculate upload stats” to calculate them.');
		} else if (result && result.files.length === 0) {
			empty.hidden = false;
			setText(empty, 'None of the shared files has been uploaded yet.');
		} else {
			empty.hidden = true;
		}
	}

	async function loadResult(started) {
		if (loading === started) {
			return;
		}
		loading = started;
		try {
			const data = await ctx.api.uploadStats();
			if (loading !== started) {
				return;
			}
			result = { started_utc: data.started_utc, files: Array.isArray(data.files) ? data.files : [] };
			renderList();
			render();
		} catch (error) {
			if (loading === started && error.kind !== 'aborted' && error.kind !== 'unauthorized') {
				ctx.notice(`Cannot load the upload stats: ${error.message}`, true);
			}
		} finally {
			if (loading === started) {
				loading = null;
			}
		}
	}

	function apply(next) {
		const previous = status?.status;
		status = next;
		const running = next.status === IN_PROGRESS;
		if (running) {
			sawRunning = true;
		} else {
			poller.stop();
			if (sawRunning && previous === IN_PROGRESS) {
				const outcome = next.last_outcome;
				if (outcome === 'timeout') {
					ctx.notice('The calculation took more than 5 minutes and was stopped. The previous results are kept.', true);
				} else if (outcome === 'error') {
					ctx.notice('The calculation failed. The previous results are kept.', true);
				} else if (outcome === 'cancelled') {
					ctx.notice('Calculation cancelled.');
				} else {
					ctx.notice('Upload stats calculated.');
				}
			}
		}
		// The stored result: the finished one, or while running the one from before.
		const wanted = next.status === DONE ? next.started_utc : running ? next.previous_started_utc : null;
		if (!wanted) {
			if (result) {
				result = null;
				renderList();
			}
		} else if (!result || result.started_utc !== wanted) {
			loadResult(wanted);
		}
		render();
	}

	const poller = ctx.poll('upload-stats', async () => apply(await ctx.api.uploadStatsStatus()), 3000);

	async function command(run) {
		busy = true;
		render();
		try {
			apply(await run());
		} catch (error) {
			if (error.kind !== 'aborted' && error.kind !== 'unauthorized') {
				ctx.notice(error.message, true);
			}
		} finally {
			busy = false;
			render();
			if (status?.status === IN_PROGRESS) {
				poller.start();
			}
		}
	}

	calculate.addEventListener('click', () => command(() => ctx.api.startUploadStats()));
	cancel.addEventListener('click', async () => {
		if (status?.status === DONE) {
			const ok = await confirmDialog({
				title: 'Delete the upload stats?',
				message: 'This deletes the results of the last calculation.',
				confirmLabel: 'Delete',
			});
			if (!ok) {
				return;
			}
		}
		command(() => ctx.api.cancelUploadStats());
	});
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
	poller.start();

	return {
		unmount() {
			poller.stop();
			loading = null;
			document.removeEventListener('click', onDocumentClick);
		},
	};
}
