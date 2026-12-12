// Pure formatting and parsing helpers.

const UNITS = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
const SIZE_FACTORS = { KB: 1024, MB: 1024 ** 2, GB: 1024 ** 3 };

export function formatBytes(value) {
	if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
		return '–';
	}
	let n = value;
	let unit = 0;
	while (n >= 1024 && unit < UNITS.length - 1) {
		n /= 1024;
		unit++;
	}
	if (unit === 0) {
		return `${Math.round(n)} B`;
	}
	return `${n.toFixed(n < 10 ? 2 : n < 100 ? 1 : 0)} ${UNITS[unit]}`;
}

export function formatRate(value) {
	const text = formatBytes(value);
	return text === '–' ? text : `${text}/s`;
}

// Completed percentage, 0 to 100 with one decimal, never above 100.
export function percent(done, total) {
	if (!(total > 0) || !(done > 0)) {
		return 0;
	}
	return Math.min(100, Math.floor((done / total) * 1000) / 10);
}

export function formatPercent(value) {
	return `${Number.isInteger(value) ? value : value.toFixed(1)}%`;
}

// Parse a size field plus a KB/MB/GB unit (1024 based) into bytes.
// Returns {empty: true}, {bytes} or {error}.
export function parseSize(text, unit) {
	const trimmed = String(text ?? '').trim();
	if (trimmed === '') {
		return { empty: true };
	}
	const factor = SIZE_FACTORS[unit];
	if (!factor) {
		return { error: 'Unknown size unit.' };
	}
	if (!/^(\d+(\.\d*)?|\.\d+)$/.test(trimmed)) {
		return { error: 'Enter a size as a plain non-negative number.' };
	}
	const bytes = Math.round(Number(trimmed) * factor);
	if (!Number.isSafeInteger(bytes)) {
		return { error: 'The size is too large.' };
	}
	return { bytes };
}

// Parse a non-negative whole number (minimum sources).
export function parseCount(text) {
	const trimmed = String(text ?? '').trim();
	if (trimmed === '') {
		return { empty: true };
	}
	if (!/^\d{1,9}$/.test(trimmed)) {
		return { error: 'Enter a whole number.' };
	}
	return { value: Number(trimmed) };
}

export function formatSeconds(seconds) {
	const s = Math.max(0, Math.ceil(seconds));
	return s >= 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s} s`;
}

export function formatEta(seconds) {
	if (!Number.isInteger(seconds) || seconds < 0) {
		return 'Unknown';
	}
	const pad = (n) => String(n).padStart(2, '0');
	const minutes = Math.floor(seconds / 60);
	const hours = Math.floor(minutes / 60);
	if (minutes === 0) {
		return `${pad(seconds)} s`;
	}
	if (hours === 0) {
		return `${minutes}:${pad(seconds % 60)} min`;
	}
	const mm = pad(minutes % 60);
	return hours < 24 ? `${hours}:${mm} h` : `${Math.floor(hours / 24)} d ${pad(hours % 24)}:${mm} h`;
}

export function humanStatus(status) {
	return String(status ?? 'unknown').replace(/_/g, ' ');
}

export const HASH_PATTERN = /^[0-9a-f]{32}$/;

// Size with two decimals in the largest 1024-based unit below the value: B, KB, MB, GB, TB.
export function formatSize2(value) {
	if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
		return '–';
	}
	if (value < 1024) {
		return `${Math.round(value)} B`;
	}
	const units = ['KB', 'MB', 'GB', 'TB'];
	let n = value / 1024;
	let unit = 0;
	while (n >= 1024 && unit < units.length - 1) {
		n /= 1024;
		unit++;
	}
	return `${n.toFixed(2)} ${units[unit]}`;
}

// Uploaded bytes per byte of file, two decimals.
export function formatRatio(uploaded, size) {
	if (!(size > 0) || typeof uploaded !== 'number' || !(uploaded >= 0)) {
		return '–';
	}
	return (uploaded / size).toFixed(2);
}

// "2026-12-11T19:03:40Z" -> "2026-12-11 19:03"; anything else -> "–".
export function formatUtc(value) {
	const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}):\d{2}Z$/.exec(String(value ?? ''));
	return match ? `${match[1]} ${match[2]}` : '–';
}
