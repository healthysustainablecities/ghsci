// Shared SSR-guarded localStorage JSON helpers for the store layer.
//
// Every store that caches UI/device state in localStorage repeated the same
// pattern: an SSR guard (this is an `ssr=false` SPA, but the guard keeps the
// modules import-safe during prerender/SSR), a `getItem` + `JSON.parse` in a
// try/catch that falls back on any error/missing, and a best-effort `setItem`
// whose try/catch swallows quota errors (a full/blocked store must never break
// the app). These two helpers are that single source of truth.
import { browser } from '$app/environment';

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
