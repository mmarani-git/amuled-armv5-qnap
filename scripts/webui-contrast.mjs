#!/usr/bin/env node
// WCAG 2.x contrast ratios of the web UI palette (webui/style.css) in the light and dark schemes.
// usage: node scripts/webui-contrast.mjs   (exits non-zero below the thresholds)
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const css = readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'webui', 'style.css'), 'utf8');

function variables(block) {
	return Object.fromEntries([...block.matchAll(/--([\w-]+):\s*(#[0-9a-fA-F]{6})\s*;/g)].map((m) => [m[1], m[2]]));
}
const light = variables(/:root\s*{([^}]*)}/.exec(css)[1]);
const dark = { ...light, ...variables(/prefers-color-scheme:\s*dark\)\s*{\s*:root\s*{([^}]*)}/.exec(css)[1]) };

const channel = (v) => {
	const c = v / 255;
	return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
};
const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
const luminance = (hex) => {
	const [r, g, b] = rgb(hex).map(channel);
	return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const ratio = (a, b) => {
	const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
	return (hi + 0.05) / (lo + 0.05);
};

// [foreground, background, minimum]: 4.5 for text, 3 for UI components and graphics
const pairs = [
	['text', 'bg', 4.5], ['text', 'surface', 4.5], ['muted', 'surface', 4.5], ['muted', 'bg', 4.5],
	['accent-text', 'accent', 4.5], ['surface', 'danger', 4.5], ['danger', 'surface', 4.5], ['danger', 'bg', 4.5],
	['warn-text', 'warn-bg', 4.5], ['bad-text', 'bad-bg', 4.5], ['accent', 'surface', 3], ['accent', 'bg', 3],
	['border', 'surface', 3], ['border', 'bg', 3], ['ok', 'surface', 3], ['danger', 'surface', 3],
];

let failed = 0;
for (const [name, scheme] of [['light', light], ['dark', dark]]) {
	console.log(`${name}:`);
	for (const [fg, bg, min] of [...pairs, ['accent-text', 'accent-hover', 4.5]]) {
		const value = ratio(scheme[fg], scheme[bg]);
		const ok = value >= min;
		failed += ok ? 0 : 1;
		console.log(`  ${ok ? 'PASS' : 'FAIL'} ${fg.padEnd(12)} on ${bg.padEnd(12)} ${value.toFixed(2)}:1 (min ${min})`);
	}
}
process.exit(failed ? 1 : 0);
