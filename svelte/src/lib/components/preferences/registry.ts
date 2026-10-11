import type { Component } from 'svelte';
import MapPreferences from './MapPreferences.svelte';
import AppearancePreferences from './AppearancePreferences.svelte';
import LanguagePreferences from './LanguagePreferences.svelte';

type PreferenceGroup = {
	id: string;
	label: string;
	component: Component;
};

export const PREFERENCE_GROUPS: PreferenceGroup[] = [
	{
		id: 'maps',
		label: 'Maps',
		component: MapPreferences
	},
	{
		id: 'appearance',
		label: 'Appearance',
		component: AppearancePreferences
	},
	{
		id: 'language',
		label: 'Language',
		component: LanguagePreferences
	}
];
