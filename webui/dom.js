// Small DOM helpers. Data is only ever put into the page with textContent or attributes.

export function el(tag, props = {}, ...children) {
	const node = document.createElement(tag);
	for (const [key, value] of Object.entries(props)) {
		if (value === undefined || value === null || value === false) {
			continue;
		}
		if (key === 'class') {
			node.className = value;
		} else if (key === 'text') {
			node.textContent = value;
		} else if (key.startsWith('on')) {
			node.addEventListener(key.slice(2), value);
		} else {
			node.setAttribute(key, value === true ? '' : String(value));
		}
	}
	for (const child of children) {
		if (child !== null && child !== undefined) {
			node.append(child);
		}
	}
	return node;
}

export function setText(node, text) {
	if (node.textContent !== text) {
		node.textContent = text;
	}
}

// Truncated visually by CSS; the full text stays available as the title.
export function setLongText(node, text) {
	setText(node, text);
	if (node.title !== text) {
		node.title = text;
	}
}

// Make parent's children match items, in order, reusing the row of an existing key so that focus
// and scroll position survive a refresh. create(item) builds a row, update(row, item) refreshes it.
export function reconcile(parent, items, keyOf, create, update, rows) {
	const wanted = new Set();
	let cursor = parent.firstElementChild;
	for (const item of items) {
		const key = keyOf(item);
		wanted.add(key);
		let row = rows.get(key);
		if (!row) {
			row = create(item);
			rows.set(key, row);
		}
		update(row, item);
		if (row !== cursor) {
			parent.insertBefore(row, cursor);
		} else {
			cursor = cursor.nextElementSibling;
		}
	}
	for (const [key, row] of rows) {
		if (!wanted.has(key)) {
			row.remove();
			rows.delete(key);
		}
	}
}

// An accessible modal confirmation. Resolves true only for the confirm button; focus starts on
// Cancel and returns to the element that had it.
export function confirmDialog({ title, message, confirmLabel }) {
	return new Promise((resolve) => {
		const previous = document.activeElement;
		const cancel = el('button', { type: 'button', class: 'btn', text: 'Cancel' });
		const ok = el('button', { type: 'button', class: 'btn danger', text: confirmLabel });
		const heading = el('h2', { id: 'dialog-title', text: title });
		const dialog = el('dialog', { class: 'modal', 'aria-labelledby': 'dialog-title', 'aria-describedby': 'dialog-text' },
			heading, el('p', { id: 'dialog-text', text: message }), el('div', { class: 'actions' }, cancel, ok));
		let result = false;
		ok.addEventListener('click', () => {
			result = true;
			dialog.close();
		});
		cancel.addEventListener('click', () => dialog.close());
		dialog.addEventListener('close', () => {
			dialog.remove();
			if (previous && previous.isConnected) {
				previous.focus();
			}
			resolve(result);
		});
		document.body.append(dialog);
		dialog.showModal();
		cancel.focus();
	});
}
