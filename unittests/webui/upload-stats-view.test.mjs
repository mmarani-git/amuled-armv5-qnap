import assert from 'node:assert/strict';
import test from 'node:test';
import { mount } from '../../webui/views/upload-stats.js';
import { SORT_FIELDS } from '../../webui/upload-stats-sort.js';

class Element {
	constructor(tag) {
		this.tag = tag;
		this.children = [];
		this.attributes = {};
		this.listeners = {};
		this.hidden = false;
	}
	setAttribute(key, value) { this.attributes[key] = value; }
	append(...children) {
		for (const child of children) {
			if (child?.tag === '#fragment') {
				this.children.push(...child.children);
			} else {
				this.children.push(child);
			}
		}
	}
	replaceChildren(...children) { this.children = []; this.append(...children); }
	addEventListener(type, fn) { this.listeners[type] = fn; }
	contains() { return false; }
}

function find(node, predicate) {
	if (predicate(node)) return node;
	for (const child of node.children ?? []) {
		const found = typeof child === 'object' && find(child, predicate);
		if (found) return found;
	}
	return null;
}

test('cards put the selected sort field first and calculation waits without polling', async () => {
	globalThis.document = {
		createElement: (tag) => new Element(tag),
		createDocumentFragment: () => new Element('#fragment'),
		addEventListener() {},
		removeEventListener() {},
	};
	const root = new Element('root');
	let finish;
	const calculating = new Promise((resolve) => { finish = resolve; });
	let loads = 0;
	const result = { started_utc: '2026-12-11T19:00:00Z', files: [{
		name: 'movie.avi', size: 1024, uploaded: 4096, requests: 2, accepted: 1,
		last_uploaded_utc: null, shared_since_utc: null,
	}] };
	const view = mount(root, {
		api: { uploadStats: async () => { loads++; return result; }, startUploadStats: () => calculating },
		notice() {},
		poll() { throw new Error('upload stats must not poll'); },
	});
	await new Promise((resolve) => setImmediate(resolve));
	const grid = () => find(root, (node) => node.className === 'ustat-grid');
	const firstLabel = () => grid().children[0].children[0].children[1];
	assert.equal(firstLabel(), 'Uploaded');
	assert.equal(grid().children[0].className, 'ustat-sort-field');
	const menu = find(root, (node) => node.className === 'ustat-sort-menu');
	const keyName = menu.children[0].children[1].children[0].attributes.name;
	for (const { key, label } of SORT_FIELDS) {
		menu.listeners.change({ target: { name: keyName, value: key } });
		assert.ok(firstLabel().startsWith(label), `${key} should be the first field`);
	}
	const button = find(root, (node) => node.textContent === 'Calculate upload stats');
	const spinner = find(root, (node) => node.className === 'ustat-progress');
	const pending = button.listeners.click();
	assert.equal(spinner.hidden, false);
	assert.equal(button.disabled, true);
	assert.equal(loads, 1);
	finish();
	await pending;
	assert.equal(loads, 2);
	assert.equal(spinner.hidden, true);
	assert.equal(button.disabled, false);
	view.unmount();
	delete globalThis.document;
});

test('a missing result is empty and calculation failures are reported', async () => {
	globalThis.document = {
		createElement: (tag) => new Element(tag),
		createDocumentFragment: () => new Element('#fragment'),
		addEventListener() {},
		removeEventListener() {},
	};
	const notices = [];
	const root = new Element('root');
	const view = mount(root, {
		api: {
			uploadStats: async () => { throw Object.assign(new Error('missing'), { status: 404 }); },
			startUploadStats: async () => { throw new Error('calculation failed'); },
		},
		notice: (...args) => notices.push(args),
	});
	await new Promise((resolve) => setImmediate(resolve));
	assert.equal(find(root, (node) => node.className === 'empty').hidden, false);
	const button = find(root, (node) => node.textContent === 'Calculate upload stats');
	await button.listeners.click();
	assert.deepEqual(notices, [['calculation failed', true]]);
	assert.equal(button.disabled, false);
	view.unmount();
	delete globalThis.document;
});
