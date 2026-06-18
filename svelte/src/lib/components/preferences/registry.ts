import type { Component } from 'svelte';
import MapPreferences from './MapPreferences.svelte';

export type PreferenceGroup = {
	id: string;
	label: string;
	component: Component;
};

export const PREFERENCE_GROUPS: PreferenceGroup[] = [
	{
		id: 'maps',
		label: 'Maps',
		component: MapPreferences
	}
];
