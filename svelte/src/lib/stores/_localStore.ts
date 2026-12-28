// localStorage as JSON, for the store layer. The `browser` guards keep the stores
// importable in Node (unit tests, build analysis), though the app is `ssr=false`.
import { browser } from '$app/env';

/** Read + JSON.parse a localStorage value, returning `fallback` on SSR, a
 *  missing key, or any parse error. */
export function readJson<T>(key: string, fallback: T): T {
	if (!browser) return fallback;
	try {
		const raw = localStorage.getItem(key);
		return raw ? (JSON.parse(raw) as T) : fallback;
	} catch (e) {
		console.error(`Failed to read "${key}" from localStorage:`, e);
		return fallback;
	}
}

/** Best-effort JSON write to localStorage. No-op on SSR; swallows quota/blocked
 *  errors so a full store can never abort the caller. */
export function writeJson(key: string, value: unknown): void {
	if (!browser) return;
	try {
		localStorage.setItem(key, JSON.stringify(value));
	} catch (e) {
		console.warn(`LocalStorage unavailable; "${key}" not saved.`, e);
	}
}
