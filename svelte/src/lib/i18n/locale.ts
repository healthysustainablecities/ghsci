// Which language the app speaks, in this order (the language study's D2/D3):
//
//   1. the user's own choice: saved on this device, and on the account so it
//      follows them to other devices (`adoptAccountLanguage`);
//   2. the browser's languages, matched against the RELEASED languages only, so
//      an unreviewed preview language is never picked for anyone;
//   3. English.
//
// Paraglide resolves the locale through the two custom strategies below, then
// its `baseLocale`. Both ignore Paraglide's write-back (it saves whatever it
// resolved on first use): with the built-in localStorage strategy the browser's
// language would be frozen into a "choice" on the first visit, and "follow the
// browser" would stop following it. Only an explicit choice is saved.
//
// Registered from `hooks.client.ts`, before anything renders a message.
import {
	baseLocale,
	defineCustomClientStrategy,
	getLocale,
	locales
} from '#lib/paraglide/runtime.js';

/** This device's copy of the user's choice; absent means "follow the browser".
 *  Device-level, so it survives sign-out like the theme. */
export const CHOICE_KEY = 'ghsci_ui_language';

/** The languages offered without asking: stable and beta (`languages.json`),
 *  among the ones this build has messages for. */
const RELEASED: readonly string[] = __UI_LANGUAGES__
	.filter((language) => language.status !== 'preview')
	.map((language) => language.tag)
	.filter((tag) => (locales as readonly string[]).includes(tag));

/** The best of `available` for the browser's `requested` languages, or
 *  undefined. Each request is tried as given, then by its likely script
 *  (`zh-TW` → `zh-Hant`), then by its bare language only when that is the same
 *  script (so Traditional Chinese never falls back to Simplified). The server
 *  does the same with CLDR's parents (`ghsci.i18n.languages.negotiate`). */
export function matchBrowserLanguage(
	requested: readonly string[],
	available: readonly string[]
): string | undefined {
	const byKey = new Map(available.map((tag) => [tag.toLowerCase(), tag]));
	for (const tag of requested) {
		for (const candidate of candidates(tag)) {
			const match = byKey.get(candidate.toLowerCase());
			if (match) return match;
		}
	}
	return undefined;
}

function candidates(tag: string): string[] {
	let locale: Intl.Locale;
	try {
		locale = new Intl.Locale(tag).maximize();
	} catch {
		return []; // not a well-formed tag
	}
	const { language, script } = locale;
	const usual = new Intl.Locale(language).maximize().script;
	return script === usual
		? [tag, `${language}-${script}`, language]
		: [tag, `${language}-${script}`];
}

/** This device's choice, or undefined when it follows the browser. */
export function storedChoice(): string | undefined {
	try {
		const tag = localStorage.getItem(CHOICE_KEY);
		return tag && (locales as readonly string[]).includes(tag) ? tag : undefined;
	} catch {
		return undefined; // storage blocked
	}
}

/** Adopt the account's language on this device: a choice saved elsewhere wins
 *  over this device's. Reloads when that changes the language, the way Figma
 *  applies a language change. */
export function adoptAccountLanguage(tag: string | null | undefined): void {
	if (!tag || !(locales as readonly string[]).includes(tag) || storedChoice() === tag) return;
	try {
		localStorage.setItem(CHOICE_KEY, tag);
	} catch {
		return;
	}
	if (getLocale() !== tag) location.reload();
}

/** The language "follow the browser" gives on this device now. */
export function browserLanguage(): string {
	return matchBrowserLanguage(navigator.languages, RELEASED) ?? baseLocale;
}

/** Make `tag` this device's language (null: follow the browser) and reload into
 *  it. The account is the caller's to save first (`authStore.saveLanguage`). */
export function chooseLanguage(tag: string | null): void {
	try {
		if (tag) localStorage.setItem(CHOICE_KEY, tag);
		else localStorage.removeItem(CHOICE_KEY);
	} catch {
		// Storage blocked: the account, when signed in, still carries the choice.
	}
	location.reload();
}

export function registerLocaleStrategies(): void {
	defineCustomClientStrategy('custom-choice', {
		getLocale: storedChoice,
		setLocale: () => {}
	});
	defineCustomClientStrategy('custom-browser', {
		getLocale: browserLanguage,
		setLocale: () => {}
	});
}
