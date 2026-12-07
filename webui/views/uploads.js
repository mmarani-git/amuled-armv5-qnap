// The uploads view: the clients that currently hold an upload slot.
import { el, setLongText, setText } from '../dom.js';
import { formatBytes, formatRate } from '../format.js';

export function mount(root, ctx) {
	const rows = new Map();
	let nextId = 0;
	const count = el('p', { class: 'summary', text: 'Active uploads: –' });
	const empty = el('p', { class: 'empty', text: 'Nobody is downloading from you right now.', hidden: true });
	const more = el('p', { class: 'notice-line', hidden: true });
	const attribution = el('p', { class: 'notice-line geoip-attribution', hidden: true });
	const table = el('table', { class: 'grid uploads' },
		el('caption', { class: 'sr-only', text: 'Active uploads' }),
		el('thead', {}, el('tr', {}, ...['File', 'Upload rate', 'Uploaded this session']
			.map((h) => el('th', { scope: 'col', text: h })))));
	const wrap = el('div', { class: 'table-wrap', hidden: true }, table);
	root.replaceChildren(el('h2', { text: 'Uploads', tabindex: '-1' }), count, empty, more, wrap, attribution);
	let geoipSource;

	function create() {
		const name = el('span', { class: 'ellipsis' });
		const image = el('img', { width: 16, height: 12, alt: '', class: 'upload-flag' });
		const button = el('button', { type: 'button', class: 'btn upload-disclosure', 'aria-expanded': 'false' },
			image, el('span', { text: 'Details' }));
		const details = el('dl', { class: 'upload-client' });
		const values = {};
		for (const [key, label] of Object.entries({
			peer: 'Peer name', software: 'Client software', address: 'Address and port',
			rate: 'Upload rate', total: 'Uploaded this session',
		})) {
			values[key] = el('dd');
			details.append(el('dt', { text: label }), values[key]);
		}
		const detailRow = el('tr', { class: 'upload-detail', hidden: true, id: `upload-detail-${++nextId}` },
			el('td', { colspan: 3 }, details));
		button.setAttribute('aria-controls', detailRow.id);
		button.addEventListener('click', () => {
			detailRow.hidden = !detailRow.hidden;
			button.setAttribute('aria-expanded', String(!detailRow.hidden));
		});
		image.addEventListener('error', () => {
			button.setAttribute('aria-label', `${button.detailsLabel}; estimated IP location: unknown`);
			if (image.dataset.fallback === 'true') {
				image.hidden = true;
			} else {
				image.dataset.fallback = 'true';
				image.removeAttribute('srcset');
				image.src = '/ui/flags/unknown.png';
			}
		});
		const rate = el('td', { 'data-label': 'Upload rate' });
		const total = el('td', { 'data-label': 'Uploaded this session' });
		const row = el('tr', {}, el('td', { class: 'name', 'data-label': 'File' },
			el('div', { class: 'upload-file' }, button, name)), rate, total);
		const group = el('tbody', {}, row, detailRow);
		group.parts = { name, rate, total, image, button, values };
		return group;
	}

	function update(row, item) {
		const { name, rate, total, image, button, values } = row.parts;
		const client = item.client || {};
		const country = /^[a-z]{2}$/.test(client.country) ? client.country : 'unknown';
		setLongText(name, item.name);
		setText(rate, formatRate(item.upload_rate));
		setText(total, formatBytes(item.session_uploaded));
		button.detailsLabel = `Client details for ${item.name}, ${client.name || 'unknown peer'}`;
		if (image.dataset.country !== country) {
			image.dataset.country = country;
			image.dataset.fallback = 'false';
			image.hidden = false;
			image.srcset = `/ui/flags/${country}-2x.png 2x, /ui/flags/${country}-3x.png 3x`;
			image.src = `/ui/flags/${country}.png`;
		}
		const location = country === 'unknown' || image.dataset.fallback === 'true' ? 'unknown' : country.toUpperCase();
		button.setAttribute('aria-label', `${button.detailsLabel}; estimated IP location: ${location}`);
		setText(values.peer, client.name || 'Unknown');
		setText(values.software, client.software || 'Unknown');
		const address = client.address || '';
		const host = address.includes(':') ? `[${address}]` : address;
		setText(values.address, address ? `${host}:${client.port || 0}` : 'Unknown');
		setText(values.rate, formatRate(item.upload_rate));
		setText(values.total, formatBytes(item.session_uploaded));
	}

	const poller = ctx.poll('uploads', async () => {
		const data = await ctx.api.uploads();
		if (data.geoip_source !== geoipSource) {
			geoipSource = data.geoip_source;
			attribution.replaceChildren();
			attribution.hidden = !['dbip', 'maxmind', 'custom'].includes(geoipSource);
			if (geoipSource === 'dbip') {
				attribution.append('IP-to-Country data by ',
					el('a', { href: 'https://db-ip.com', text: 'DB-IP.com', rel: 'noreferrer' }),
					' (', el('a', { href: 'https://creativecommons.org/licenses/by/4.0/',
						text: 'CC BY 4.0', rel: 'noreferrer' }), ').');
			} else if (geoipSource === 'maxmind') {
				attribution.append('This product includes GeoLite2 data created by ',
					el('a', { href: 'https://www.maxmind.com', text: 'MaxMind', rel: 'noreferrer' }), '.');
			} else if (geoipSource === 'custom') {
				attribution.textContent = 'IP-to-Country data: custom database. See its provider for attribution and license.';
			}
		}
		const wanted = new Set();
		let cursor = table.tBodies[0] || null;
		const focused = document.activeElement;
		for (const item of data.uploads) {
			const key = JSON.stringify([item.client?.id, item.hash]);
			wanted.add(key);
			let group = rows.get(key);
			if (!group) {
				group = create();
				rows.set(key, group);
			}
			update(group, item);
			if (group !== cursor) {
				table.insertBefore(group, cursor);
			} else {
				cursor = cursor.nextElementSibling;
			}
		}
		for (const [key, group] of rows) {
			if (!wanted.has(key)) {
				group.remove();
				rows.delete(key);
			}
		}
		// Moving a focused tbody with insertBefore can blur its button in older browsers.
		if (focused?.isConnected && table.contains(focused) && document.activeElement !== focused) {
			focused.focus({ preventScroll: true });
		}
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
