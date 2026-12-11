// Fetch wrapper for the daemon's REST API: bearer token, timeouts, error classification.

import { HASH_PATTERN } from './format.js';

export const DEFAULT_TIMEOUT_MS = 15000;
export const LOGIN_TIMEOUT_MS = 90000;
// The stored upload statistics can be a few megabytes.
export const UPLOAD_STATS_TIMEOUT_MS = 60000;

// kind: 'unauthorized' (401), 'locked' (429), 'busy' (503/504), 'timeout', 'network', 'aborted',
// 'http' (any other status), 'protocol' (a body that is not the JSON promised).
export class ApiError extends Error {
	constructor(kind, message, { status = 0, retryAfter = null } = {}) {
		super(message);
		this.name = 'ApiError';
		this.kind = kind;
		this.status = status;
		this.retryAfter = retryAfter;
	}
}

// Retry-After as whole seconds (delta form or HTTP date), clamped to 1..3600; null when absent or invalid.
export function parseRetryAfter(value, now = Date.now()) {
	if (value == null) {
		return null;
	}
	const text = String(value).trim();
	let seconds;
	if (/^\d{1,9}$/.test(text)) {
		seconds = Number(text);
	} else {
		const when = /[A-Za-z]/.test(text) ? Date.parse(text) : NaN;
		if (Number.isNaN(when)) {
			return null;
		}
		seconds = Math.ceil((when - now) / 1000);
	}
	return Math.min(3600, Math.max(1, seconds));
}

export function createClient({
	fetchFn = (...args) => globalThis.fetch(...args),
	getToken = () => null,
	onUnauthorized = () => {},
	timeoutMs = DEFAULT_TIMEOUT_MS,
	setTimer = (fn, ms) => setTimeout(fn, ms),
	clearTimer = (id) => clearTimeout(id),
	now = () => Date.now(),
} = {}) {
	async function request(method, path, { body, timeout = timeoutMs, signal, auth = true } = {}) {
		const controller = new AbortController();
		let timedOut = false;
		const timer = setTimer(() => {
			timedOut = true;
			controller.abort();
		}, timeout);
		const onAbort = () => controller.abort();
		if (signal) {
			if (signal.aborted) {
				controller.abort();
			} else {
				signal.addEventListener('abort', onAbort, { once: true });
			}
		}
		const headers = { Accept: 'application/json' };
		const token = auth ? getToken() : null;
		if (token) {
			headers.Authorization = `Bearer ${token}`;
		}
		const init = { method, headers, signal: controller.signal, cache: 'no-store', credentials: 'omit' };
		if (body !== undefined) {
			headers['Content-Type'] = 'application/json';
			init.body = JSON.stringify(body);
		}
		try {
			let response;
			try {
				response = await fetchFn(path, init);
			} catch (error) {
				if (timedOut) {
					throw new ApiError('timeout', 'The daemon did not answer in time.');
				}
				if (controller.signal.aborted) {
					throw new ApiError('aborted', 'The request was cancelled.');
				}
				throw new ApiError('network', 'Cannot reach the daemon.');
			}
			let data = null;
			if (response.status !== 204) {
				try {
					data = await response.json();
				} catch (error) {
					if (timedOut) {
						throw new ApiError('timeout', 'The daemon did not answer in time.');
					}
					data = undefined;
				}
			}
			if (response.ok) {
				if (data === undefined) {
					throw new ApiError('protocol', 'The daemon sent an unexpected answer.', { status: response.status });
				}
				return data;
			}
			const message = data && typeof data.error === 'string' ? data.error : `HTTP ${response.status}`;
			const retryAfter = parseRetryAfter(response.headers.get('Retry-After'), now());
			const status = response.status;
			if (status === 401) {
				if (token) {
					onUnauthorized();
				}
				throw new ApiError('unauthorized', message, { status });
			}
			if (status === 429) {
				throw new ApiError('locked', message, { status, retryAfter: retryAfter ?? 60 });
			}
			if (status === 503 || status === 504) {
				throw new ApiError('busy', message, { status, retryAfter: retryAfter ?? 1 });
			}
			throw new ApiError('http', message, { status, retryAfter });
		} finally {
			clearTimer(timer);
			if (signal) {
				signal.removeEventListener('abort', onAbort);
			}
		}
	}

	const checkHash = (hash) => {
		if (typeof hash !== 'string' || !HASH_PATTERN.test(hash)) {
			throw new ApiError('http', 'Invalid file hash.', { status: 400 });
		}
		return hash;
	};

	return {
		request,
		async login(password, options = {}) {
			const data = await request('POST', '/login', {
				body: { password }, timeout: LOGIN_TIMEOUT_MS, auth: false, ...options,
			});
			if (!data || typeof data.token !== 'string' || data.token === '') {
				throw new ApiError('protocol', 'The daemon sent an unexpected answer.');
			}
			return data.token;
		},
		stats: (options) => request('GET', '/stats', options),
		downloads: (options) => request('GET', '/downloads', options),
		uploads: (options) => request('GET', '/uploads', options),
		startSearch: (params, options) => request('POST', '/search', { ...options, body: params }),
		searchPage: (offset, limit, options) => request('GET', `/search?offset=${offset | 0}&limit=${limit | 0}`, options),
		stopSearch: (options) => request('DELETE', '/search', options),
		uploadStatsStatus: (options) => request('GET', '/upload-stats/status', options),
		uploadStats: (options) => request('GET', '/upload-stats', { timeout: UPLOAD_STATS_TIMEOUT_MS, ...options }),
		startUploadStats: (options) => request('POST', '/upload-stats', options),
		cancelUploadStats: (options) => request('POST', '/upload-stats/cancel', options),
		addDownload: (hash, options) => request('POST', '/downloads', { ...options, body: { hash: checkHash(hash) } }),
		downloadAction: (hash, action, options) => {
			if (!['pause', 'resume', 'cancel'].includes(action)) {
				throw new ApiError('http', 'Unknown action.', { status: 400 });
			}
			return request('POST', `/downloads/${checkHash(hash)}/${action}`, options);
		},
	};
}
