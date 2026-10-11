import type { Component } from 'svelte';
import * as m from '#lib/paraglide/messages.js';
import MapPreferences from './MapPreferences.svelte';
import AppearancePreferences from './AppearancePreferences.svelte';
import LanguagePreferences from './LanguagePreferences.svelte';

type PreferenceGroup = {
	id: string;
	label: string;
	component: Component;
};

export const PREFERENCE_GROUPS: PreferenceGroup[] = [
	// Labels are getters: a message resolves when read, once the app's language
	// is known, not when this module loads.
	{
		id: 'maps',
		get label() {
			return m.preferences_maps();
		},
		component: MapPreferences
	},
	{
		id: 'appearance',
		get label() {
			return m.appearance_title();
		},
		component: AppearancePreferences
	},
	{
		id: 'language',
		get label() {
			return m.language_title();
		},
		component: LanguagePreferences
	}
];
