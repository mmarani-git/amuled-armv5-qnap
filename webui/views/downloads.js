// The downloads view: the download queue with pause, resume and cancel.
import { confirmDialog, el, reconcile, setLongText, setText } from '../dom.js';
import { formatBytes, formatEta, formatPercent, formatRate, humanStatus, percent } from '../format.js';

const PAUSED = new Set(['paused', 'stopped']);

export function mount(root, ctx) {
	const rows = new Map();
	const tbody = el('tbody');
	const empty = el('p', { class: 'empty', text: 'No downloads in the queue.', hidden: true });
	const more = el('p', { class: 'notice-line', hidden: true });
	const table = el('table', { class: 'grid downloads' },
		el('caption', { class: 'sr-only', text: 'Download queue' }),
		el('thead', {}, el('tr', {}, ...['Name', 'Size', 'Progress', 'Speed', 'Status', 'Sources', 'ETA', 'Actions']
			.map((h) => el('th', { scope: 'col', text: h })))),
		tbody);
	const wrap = el('div', { class: 'table-wrap', hidden: true }, table);
	root.replaceChildren(el('h2', { text: 'Downloads', tabindex: '-1' }), empty, more, wrap);

	function cell(label, ...children) {
		return el('td', { 'data-label': label }, ...children);
	}

	function create(item) {
		const row = el('tr');
		const name = el('span', { class: 'ellipsis' });
		const bar = el('progress', { max: 100, value: 0 });
		const barText = el('span', { class: 'bar-text' });
		const toggle = el('button', { type: 'button', class: 'btn' });
		const cancel = el('button', { type: 'button', class: 'btn danger-outline', text: 'Cancel' });
		const p = {
			name, bar, barText, toggle, cancel,
			size: cell('Size'), speed: cell('Speed'), status: cell('Status'),
			sources: cell('Sources'), eta: cell('ETA'),
		};
		row.parts = p;
		row.dataset.hash = item.hash;
		toggle.addEventListener('click', () => act(row, PAUSED.has(row.item.status) ? 'resume' : 'pause'));
		cancel.addEventListener('click', () => cancelItem(row));
		row.append(el('td', { class: 'name', 'data-label': 'Name' }, name), p.size, cell('Progress', bar, barText), p.speed, p.status, p.sources,
			p.eta, cell('Actions', el('div', { class: 'actions' }, toggle, cancel)));
		return row;
	}

	function update(row, item) {
		row.item = item;
		const p = row.parts;
		const pct = percent(item.completed_size, item.size);
		const paused = PAUSED.has(item.status);
		setLongText(p.name, item.name);
		setText(p.size, formatBytes(item.size));
		p.bar.value = pct;
		p.bar.setAttribute('aria-label', `Progress of ${item.name}`);
		setText(p.barText, formatPercent(pct));
		setText(p.speed, item.speed > 0 ? formatRate(item.speed) : '–');
		setText(p.status, humanStatus(item.status));
		p.status.dataset.status = item.status;
		setText(p.sources, `${item.transferring_sources} / ${item.sources}`);
		setText(p.eta, item.status === 'completing' ? '' : formatEta(item.eta_seconds));
		setText(p.toggle, paused ? 'Resume' : 'Pause');
		p.toggle.setAttribute('aria-label', `${paused ? 'Resume' : 'Pause'} ${item.name}`);
		p.cancel.setAttribute('aria-label', `Cancel ${item.name}`);
	}

	async function act(row, action) {
		const { toggle, cancel } = row.parts;
		const name = row.item.name;
		toggle.disabled = cancel.disabled = true;
		try {
			await ctx.api.downloadAction(row.item.hash, action);
			ctx.notice(`${{ pause: 'Paused', resume: 'Resumed', cancel: 'Cancelled' }[action]}: ${name}`);
		} catch (error) {
			if (error.kind !== 'unauthorized') {
				ctx.notice(`Could not ${action} ${name}: ${error.message}`, true);
			}
		} finally {
			toggle.disabled = cancel.disabled = false;
			poller.refresh();
		}
	}

	async function cancelItem(row) {
		const ok = await confirmDialog({
			title: 'Cancel download?',
			message: `Cancelling "${row.item.name}" deletes the partial data downloaded so far. This cannot be undone.`,
			confirmLabel: 'Delete partial data',
		});
		if (ok) {
			await act(row, 'cancel');
		}
	}

	const poller = ctx.poll('downloads', async () => {
		const data = await ctx.api.downloads();
		reconcile(tbody, data.downloads, (d) => d.hash, create, update, rows);
		empty.hidden = data.downloads.length > 0;
		wrap.hidden = data.downloads.length === 0;
		more.hidden = !data.truncated;
		if (data.truncated) {
			more.textContent = `Showing ${data.downloads.length} of ${data.total} downloads. The rest are hidden.`;
		}
	}, 3000);
	poller.start();

	return {
		unmount() {
			poller.stop();
		},
	};
}
