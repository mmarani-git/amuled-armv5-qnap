// The uploads view: the clients that currently hold an upload slot.
import { el, reconcile, setLongText, setText } from '../dom.js';
import { formatBytes, formatRate } from '../format.js';

export function mount(root, ctx) {
	const rows = new Map();
	const tbody = el('tbody');
	const count = el('p', { class: 'summary', text: 'Active uploads: –' });
	const empty = el('p', { class: 'empty', text: 'Nobody is downloading from you right now.', hidden: true });
	const more = el('p', { class: 'notice-line', hidden: true });
	const table = el('table', { class: 'grid uploads' },
		el('caption', { class: 'sr-only', text: 'Active uploads' }),
		el('thead', {}, el('tr', {}, ...['File', 'Upload rate', 'Uploaded this session']
			.map((h) => el('th', { scope: 'col', text: h })))),
		tbody);
	const wrap = el('div', { class: 'table-wrap', hidden: true }, table);
	root.replaceChildren(el('h2', { text: 'Uploads', tabindex: '-1' }), count, empty, more, wrap);

	// A file can be uploaded to several clients at once, so a hash is not a unique key.
	function create() {
		const name = el('span', { class: 'ellipsis' });
		const rate = el('td', { 'data-label': 'Upload rate' });
		const total = el('td', { 'data-label': 'Uploaded this session' });
		const row = el('tr', {}, el('td', { class: 'name', 'data-label': 'File' }, name), rate, total);
		row.parts = { name, rate, total };
		return row;
	}

	function update(row, item) {
		setLongText(row.parts.name, item.name);
		setText(row.parts.rate, formatRate(item.upload_rate));
		setText(row.parts.total, formatBytes(item.session_uploaded));
	}

	const poller = ctx.poll('uploads', async () => {
		const data = await ctx.api.uploads();
		const items = data.uploads.map((u, i) => ({ ...u, key: `${u.hash}#${data.uploads.slice(0, i).filter((x) => x.hash === u.hash).length}` }));
		reconcile(tbody, items, (u) => u.key, create, update, rows);
		setText(count, `Active uploads: ${data.count}`);
		empty.hidden = data.uploads.length > 0;
		wrap.hidden = data.uploads.length === 0;
		more.hidden = !data.truncated;
		if (data.truncated) {
			more.textContent = `Showing ${data.uploads.length} of ${data.count} uploads.`;
		}
	}, 3000);
	poller.start();

	return {
		unmount() {
			poller.stop();
		},
	};
}
