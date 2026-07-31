// The top-level section nav registry for the app top bar. Single source of truth
// for the cross-section navigation (mirrors `settings/sections.ts` for the
// settings sub-nav). Adding a section = add one entry here.
import type { Component } from 'svelte';
import { BarChart3, Database, Settings } from '@lucide/svelte';
import { projectPath } from './paths';

export type NavSection = {
	/** Path RELATIVE to the project root, e.g. `analysis` or `settings/general`.
	 *  Prefixed with the open project's id at render — see `lib/nav/paths.ts`. */
	href: string;
	label: string;
	icon: Component;
	/** Relative segment the section owns. Active when the pathname is `href` or is
	 *  nested under `match`, so Settings (href `settings/general`) stays active on
	 *  any `settings/*`. */
	match: string;
};

export const navSections: NavSection[] = [
	// Explore / Indicators / Results were three destinations for ONE workflow —
	// configure → run → read → change a setting → run again. They are one Analysis
	// workspace now. The old routes survive as compatibility redirects and as the
	// detail views Analysis deep-links into; they are not top-level intents.
	{ href: 'analysis', label: 'Analysis', icon: BarChart3, match: 'analysis' },
	{ href: 'data', label: 'Data', icon: Database, match: 'data' },
	{ href: 'settings/general', label: 'Settings', icon: Settings, match: 'settings' }
	// NOTE: /parity-check (TEMP legacy-parity view) is intentionally NOT here — it renders
	// as a discreet icon-only link in AppTopBar's right cluster, not a labelled tab.
];

/** Active when the pathname is the link target or any nested route under `match`.
 *  Both are project-relative, so this compares the tail of the pathname. */
export function isActive(pathname: string, s: NavSection, projectId: string): boolean {
	const href = projectPath(projectId, s.href);
	const match = projectPath(projectId, s.match);
	return pathname === href || pathname === match || pathname.startsWith(match + '/');
}
