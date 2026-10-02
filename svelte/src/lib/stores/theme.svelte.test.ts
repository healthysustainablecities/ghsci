import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { expectConsoleOutput } from '#lib/test/consoleGuard.js';
import { ThemeStore, type ThemeMode } from './theme.svelte';

const KEY = 'ghsci_theme';

// These run in real Chromium (vitest browser mode), so `matchMedia` and the DOM
// are real and SHARED across the file: stub the media query before constructing
// a store (the constructor snapshots it), restore it after, and reset <html>
// between tests. Storage is cleared per test — the file-level setup only clears
// once per file, which is not enough when every case seeds a different value.

const realMatchMedia = window.matchMedia;
let systemDark = false;
let systemListeners: ((e: MediaQueryListEvent) => void)[] = [];

/** Minimal MediaQueryList double: only what the store touches. */
function stubMatchMedia(): void {
	window.matchMedia = ((query: string) => ({
		matches: systemDark,
		media: query,
		addEventListener: (_: string, fn: (e: MediaQueryListEvent) => void) => {
			systemListeners.push(fn);
		},
		removeEventListener: (_: string, fn: (e: MediaQueryListEvent) => void) => {
			systemListeners = systemListeners.filter((l) => l !== fn);
		}
	})) as unknown as typeof window.matchMedia;
}

/** Drive the stubbed OS preference, as the browser would. */
function fireSystemChange(dark: boolean): void {
	systemDark = dark;
	for (const fn of [...systemListeners]) fn({ matches: dark } as MediaQueryListEvent);
}

/** Dispatch a cross-tab storage event (same-tab writes never fire one). */
function fireStorage(key: string | null, newValue: string | null): void {
	window.dispatchEvent(new StorageEvent('storage', { key, newValue, storageArea: localStorage }));
}

const seed = (mode: string) => localStorage.setItem(KEY, JSON.stringify(mode));
const isDark = () => document.documentElement.classList.contains('dark');

describe('ThemeStore', () => {
	beforeEach(() => {
		localStorage.clear();
		systemDark = false;
		systemListeners = [];
		stubMatchMedia();
	});

	afterEach(() => {
		localStorage.clear();
		window.matchMedia = realMatchMedia;
		document.documentElement.classList.remove('dark');
		document.documentElement.style.colorScheme = '';
	});

	it('defaults to light when nothing is stored', () => {
		expect(new ThemeStore().mode).toBe('light');
	});

	it('defaults to light even when the OS prefers dark', () => {
		systemDark = true;
		const store = new ThemeStore();
		expect(store.mode).toBe('light');
		expect(store.resolved).toBe('light');
	});

	it('falls back to light for corrupt or unknown stored values', () => {
		expectConsoleOutput(/Failed to read "ghsci_theme" from localStorage/);
		localStorage.setItem(KEY, 'not json at all');
		expect(new ThemeStore().mode).toBe('light');
		seed('sepia');
		expect(new ThemeStore().mode).toBe('light');
	});

	it('honours every stored mode', () => {
		for (const mode of ['light', 'dark', 'system'] as ThemeMode[]) {
			seed(mode);
			expect(new ThemeStore().mode).toBe(mode);
		}
	});

	it('setMode persists synchronously and repaints', () => {
		const store = new ThemeStore();
		store.setMode('dark');
		expect(JSON.parse(localStorage.getItem(KEY)!)).toBe('dark');
		expect(isDark()).toBe(true);
		expect(document.documentElement.style.colorScheme).toBe('dark');

		store.setMode('light');
		expect(JSON.parse(localStorage.getItem(KEY)!)).toBe('light');
		expect(isDark()).toBe(false);
		expect(document.documentElement.style.colorScheme).toBe('light');
	});

	it('resolves the OS preference only in system mode', () => {
		systemDark = true;
		seed('system');
		expect(new ThemeStore().resolved).toBe('dark');

		seed('light');
		expect(new ThemeStore().resolved).toBe('light');

		systemDark = false;
		seed('dark');
		expect(new ThemeStore().resolved).toBe('dark');
	});

	it('init re-snapshots the OS preference before reconciling', () => {
		// Constructed light, OS flips to dark before mount: the reconcile must use
		// the fresh value, not the stale constructor snapshot.
		seed('system');
		const store = new ThemeStore();
		systemDark = true;
		const stop = store.init();
		expect(store.resolved).toBe('dark');
		expect(isDark()).toBe(true);
		stop();
	});

	it('follows OS changes in system mode and ignores them when forced', () => {
		seed('system');
		const store = new ThemeStore();
		const stop = store.init();

		fireSystemChange(true);
		expect(store.resolved).toBe('dark');
		expect(isDark()).toBe(true);

		store.setMode('light');
		fireSystemChange(false);
		fireSystemChange(true);
		expect(store.resolved).toBe('light');
		expect(isDark()).toBe(false);
		stop();
	});

	it('syncs a theme write from another tab without writing back', () => {
		const store = new ThemeStore();
		const stop = store.init();

		fireStorage(KEY, JSON.stringify('dark'));
		expect(store.mode).toBe('dark');
		expect(isDark()).toBe(true);
		// The receiving tab must not re-persist: the writing tab owns the value.
		expect(localStorage.getItem(KEY)).toBeNull();
		stop();
	});

	it('ignores storage events for unrelated keys', () => {
		const store = new ThemeStore();
		store.setMode('dark');
		const stop = store.init();

		fireStorage('ghsci_map_prefs', JSON.stringify({ palette: 'viridis' }));
		expect(store.mode).toBe('dark');
		expect(isDark()).toBe(true);
		stop();
	});

	it('resets to light when the key is cleared, removed, or unreadable', () => {
		const store = new ThemeStore();
		const stop = store.init();

		store.setMode('dark');
		fireStorage(null, null); // another tab called localStorage.clear()
		expect(store.mode).toBe('light');

		store.setMode('dark');
		fireStorage(KEY, null); // removeItem
		expect(store.mode).toBe('light');

		store.setMode('dark');
		fireStorage(KEY, '{{ not json');
		expect(store.mode).toBe('light');
		stop();
	});

	it('cleanup detaches both listeners', () => {
		const store = new ThemeStore();
		store.init()();

		fireSystemChange(true);
		expect(store.resolved).toBe('light');

		fireStorage(KEY, JSON.stringify('dark'));
		expect(store.mode).toBe('light');
	});
});
