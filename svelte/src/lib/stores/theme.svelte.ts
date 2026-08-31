// App appearance — light / dark / system, a runes singleton persisted to
// localStorage. Device-level chrome, NOT account data: it is deliberately absent
// from `resetAll`'s PERSISTED_KEYS so it survives sign-out on a shared machine,
// the same standing as Paraglide's locale.
//
// The class is exported so tests can construct fresh instances (the singleton
// snapshots storage at import time). Persistence is a synchronous write-through
// from `setMode()` — the repo convention documented in `preferences.svelte.ts`,
// not an `$effect.root` autosave.
//
// The default is `light`, not `system`: the OS preference is honoured only when
// the user explicitly picks `system`. KEEP THE DEFAULT IN SYNC with
// `static/theme.js`.
//
// `static/theme.js` is this module's pre-paint counterpart: it resolves the same
// key before the stylesheet parses, so a light-preference user never sees a dark
// flash. KEEP THE KEY AND VALUES IN SYNC with that file.
import { browser } from '$app/environment';
import { readJson, writeJson } from './_localStore';

export type ThemeMode = 'light' | 'dark' | 'system';
export type ResolvedTheme = 'light' | 'dark';

/** KEEP IN SYNC with `static/theme.js`. */
const THEME_KEY = 'ghsci_theme';
const DARK_QUERY = '(prefers-color-scheme: dark)';

function isThemeMode(value: unknown): value is ThemeMode {
	return value === 'light' || value === 'dark' || value === 'system';
}

/** Read the OS preference. Guarded: `matchMedia` is browser-only. */
function systemPrefersDark(): boolean {
	return browser && window.matchMedia(DARK_QUERY).matches;
}

/** Flip the theme class without letting `transition-colors` lerp half the UI.
 *  A shadcn app puts transitions on interactive elements only, so an unguarded
 *  class flip repaints surfaces instantly while buttons ease over ~150ms. Same
 *  one-frame trick next-themes and mode-watcher use: kill transitions, flip,
 *  force the style recalc to commit while they are off, then restore. */
function flipClassWithoutTransitions(el: HTMLElement, dark: boolean): void {
	const style = document.createElement('style');
	style.textContent = '*,*::before,*::after{transition:none!important}';
	document.head.appendChild(style);
	el.classList.toggle('dark', dark);
	// Reading a computed property is what forces the reflow; calling
	// getComputedStyle alone does not. `void` keeps eslint's no-unused-expressions happy.
	void window.getComputedStyle(document.body).opacity;
	setTimeout(() => style.remove(), 1);
}

export class ThemeStore {
	// Private + getter so only `setMode()` can change the mode: a stray
	// `bind:value={themeStore.mode}` would update the UI, persist nothing, and
	// never flip the class. TypeScript rejects the assignment instead.
	#mode = $state<ThemeMode>('light');
	#systemDark = $state(false);

	get mode(): ThemeMode {
		return this.#mode;
	}

	/** The theme actually rendering: the mode, or the OS preference under `system`. */
	readonly resolved: ResolvedTheme = $derived(
		this.#mode === 'system' ? (this.#systemDark ? 'dark' : 'light') : this.#mode
	);

	constructor() {
		const stored = readJson<unknown>(THEME_KEY, null);
		if (isThemeMode(stored)) this.#mode = stored;
		this.#systemDark = systemPrefersDark();
	}

	/** Switch mode, persist, repaint. The only way to change the theme. */
	setMode(mode: ThemeMode): void {
		this.#mode = mode;
		writeJson(THEME_KEY, mode);
		this.apply();
	}

	/** Sync the DOM to `resolved`.
	 *
	 *  `color-scheme` is set unconditionally — it is idempotent, not animatable,
	 *  and it is the one thing that must still happen when the class already
	 *  matches (theme.js 404'd, or storage was blocked, and the inline style is
	 *  simply absent). Only the class flip, which is the expensive part, is
	 *  skipped. Note the inline style outranks the `:root`/`.dark` CSS rules
	 *  permanently once set, so every apply must keep it current. */
	apply(): void {
		if (!browser) return;
		const el = document.documentElement;
		const dark = this.resolved === 'dark';
		el.style.colorScheme = this.resolved;
		if (el.classList.contains('dark') === dark) return;
		flipClassWithoutTransitions(el, dark);
	}

	/** Attach the live listeners. Call once from the root layout's `onMount`;
	 *  the returned cleanup detaches them. */
	init(): () => void {
		if (!browser) return () => {};

		// Re-read the OS preference before reconciling: the constructor's snapshot
		// was taken at module import and may be stale by mount, and a stale value
		// here would undo the correct class `static/theme.js` already set.
		this.#systemDark = systemPrefersDark();
		this.apply();

		const media = window.matchMedia(DARK_QUERY);
		const onSystemChange = (e: MediaQueryListEvent): void => {
			this.#systemDark = e.matches;
			this.apply();
		};
		media.addEventListener('change', onSystemChange);

		// Multi-tab sync. Order matters: `key === null` (another tab called
		// clear()) must be handled BEFORE the key filter would swallow it, and
		// every other key must be ignored — without that guard an unrelated write
		// (ghsci_map_prefs, PARAGLIDE_LOCALE, …) would fall through and silently
		// reset an explicit theme choice. Never writes back.
		const onStorage = (e: StorageEvent): void => {
			if (e.storageArea && e.storageArea !== localStorage) return;
			if (e.key === null) {
				this.#mode = 'light';
			} else if (e.key !== THEME_KEY) {
				return;
			} else if (e.newValue === null) {
				this.#mode = 'light';
			} else {
				let parsed: unknown = null;
				try {
					parsed = JSON.parse(e.newValue);
				} catch {
					/* another tab wrote something unreadable; fall back below */
				}
				this.#mode = isThemeMode(parsed) ? parsed : 'light';
			}
			this.apply();
		};
		window.addEventListener('storage', onStorage);

		return () => {
			media.removeEventListener('change', onSystemChange);
			window.removeEventListener('storage', onStorage);
		};
	}
}

export const themeStore = new ThemeStore();
