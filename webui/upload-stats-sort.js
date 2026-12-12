// Sorting of the upload statistics, kept free of the DOM so it can be unit tested.

export const SORT_FIELDS = [
	{ key: 'name', label: 'File name' },
	{ key: 'size', label: 'File size' },
	{ key: 'uploaded', label: 'Uploaded' },
	{ key: 'ratio', label: 'Ratio' },
	{ key: 'requests', label: 'Requests' },
	{ key: 'accepted', label: 'Accepted' },
	{ key: 'last_uploaded_utc', label: 'Last upload' },
	{ key: 'shared_since_utc', label: 'Shared since' },
];

export const DEFAULT_SORT = { key: 'uploaded', dir: 'desc' };

function valueOf(file, key) {
	if (key === 'ratio') {
		return file.size > 0 ? file.uploaded / file.size : null;
	}
	const value = file[key];
	return value === undefined ? null : value;
}

const byName = (a, b) => String(a.name ?? '').localeCompare(String(b.name ?? ''));

// A comparator for Array.prototype.sort. Missing values go last in both directions; ties fall back
// to the file name, ascending.
export function compareBy({ key, dir }) {
	const sign = dir === 'asc' ? 1 : -1;
	return (a, b) => {
		const x = valueOf(a, key);
		const y = valueOf(b, key);
		if (x === null || y === null) {
			if (x !== y) {
				return x === null ? 1 : -1;
			}
			return byName(a, b);
		}
		let order;
		if (key === 'name') {
			order = byName(a, b);
		} else {
			// Numbers, and ISO-8601 UTC strings, which compare correctly as text.
			order = x < y ? -1 : x > y ? 1 : 0;
		}
		return order !== 0 ? sign * order : byName(a, b);
	};
}

export function sortFiles(files, sort) {
	return [...files].sort(compareBy(sort));
}
