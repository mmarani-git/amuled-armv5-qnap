// The status bar shown on every view.
import { el, setText } from '../dom.js';
import { formatBytes, formatRate } from '../format.js';

export function createStatusBar(container) {
	const cells = {};
	const add = (key, label) => {
		const value = el('dd', { text: '–' });
		cells[key] = value;
		container.append(el('div', { class: 'stat' }, el('dt', { text: label }), value));
		return value;
	};
	container.replaceChildren();
	add('download_rate', 'Down rate');
	add('upload_rate', 'Up rate');
	add('session', 'Session down / up');
	add('total', 'Total down / up');
	add('active_uploads', 'Active uploads');
	add('downloading_sources', 'Downloading sources');
	add('waiting_clients', 'Waiting clients');
	const kad = add('kad', 'Kad');
	const dot = el('span', { class: 'dot', 'aria-hidden': 'true' });
	const kadText = el('span', { text: '–' });
	kad.replaceChildren(dot, kadText);

	return {
		update(stats) {
			setText(cells.download_rate, formatRate(stats.download_rate));
			setText(cells.upload_rate, formatRate(stats.upload_rate));
			setText(cells.session, `${formatBytes(stats.session_downloaded)} / ${formatBytes(stats.session_uploaded)}`);
			setText(cells.total, `${formatBytes(stats.total_downloaded)} / ${formatBytes(stats.total_uploaded)}`);
			setText(cells.active_uploads, String(stats.active_uploads));
			setText(cells.downloading_sources, String(stats.downloading_sources));
			setText(cells.waiting_clients, String(stats.waiting_clients));
			const connected = stats.kad_connected === true;
			setText(kadText, connected ? 'Connected' : 'Not connected');
			dot.className = connected ? 'dot ok' : 'dot bad';
		},
	};
}
