import type { Component } from 'svelte';
import * as m from '#lib/paraglide/messages.js';
import { authStore } from '#lib/stores/auth.svelte.js';

type PreferenceGroup = {
	id: string;
	label: string;
	/** The section's component, imported when the section is opened: each one is
	 *  its own chunk, so one section's code (the token list's, say) is not in the
	 *  download of every other, nor of the page that lists them. */
	load: () => Promise<{ default: Component }>;
	/** Left out of the sidebar when true. Read when rendered, like `label`. */
	readonly hidden?: boolean;
};

export const PREFERENCE_GROUPS: PreferenceGroup[] = [
	// Labels are getters: a message resolves when read, once the app's language
	// is known, not when this module loads.
	{
		// First, so /preferences opens on it: its redirect runs before the app knows
		// who is signed in, so the first section must be one that is never hidden.
		id: 'language',
		get label() {
			return m.language_title();
		},
		load: () => import('./LanguagePreferences.svelte')
	},
	{
		// The theme. The account menu has the same switch, so this is only for a
		// deployment without accounts, where that menu is not shown.
		id: 'appearance',
		get label() {
			return m.appearance_title();
		},
		load: () => import('./AppearancePreferences.svelte'),
		get hidden() {
			return authStore.user !== null;
		}
	},
	{
		// For scripts and notebooks. Only with an account for a token to act as:
		// a `disabled` deployment has none.
		id: 'tokens',
		get label() {
			return m.tokens_title();
		},
		load: () => import('./TokenPreferences.svelte'),
		get hidden() {
			return authStore.user === null;
		}
	},
	{
		// Downloading your data and closing your account. Only with an account to
		// act on: a `disabled` deployment has none.
		id: 'account',
		get label() {
			return m.preferences_account();
		},
		load: () => import('./AccountPreferences.svelte'),
		get hidden() {
			return authStore.user === null;
		}
	}
];
