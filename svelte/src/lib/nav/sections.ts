// The top-level section nav registry for the app top bar. Single source of truth
// for the cross-section navigation (mirrors `settings/sections.ts` for the
// settings sub-nav). Adding a section = add one entry here.
import type { Component } from 'svelte';
import { Map, BarChart3, Calculator, Database, Settings, Scale } from '@lucide/svelte';

export type NavSection = {
	/** Where the link navigates. */
	href: string;
	label: string;
	icon: Component;
	/** Active when the pathname is `href`, equals `match`, or is nested under it.
	 *  Lets Settings (href `/settings/general`) stay active on any `/settings/*`. */
	match: string;
};

export const navSections: NavSection[] = [
	{ href: '/explore', label: 'Explore', icon: Map, match: '/explore' },
	{ href: '/indicators', label: 'Indicators', icon: Calculator, match: '/indicators' },
	{ href: '/results', label: 'Results', icon: BarChart3, match: '/results' },
	{ href: '/data', label: 'Data', icon: Database, match: '/data' },
	// TEMP: region-level indicator values vs legacy. Remove with src/routes/region-summary/.
	{ href: '/region-summary', label: 'Region check', icon: Scale, match: '/region-summary' },
	{ href: '/settings/general', label: 'Settings', icon: Settings, match: '/settings' }
];

/** Active when the pathname is the link target or any nested route under `match`. */
export function isActive(pathname: string, s: NavSection): boolean {
	return pathname === s.href || pathname === s.match || pathname.startsWith(s.match + '/');
}
