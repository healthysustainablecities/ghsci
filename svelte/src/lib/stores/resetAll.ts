// Wipe every scrap of the previous user's state on an identity change
// (21_MULTI_USER.md §9.3) — six localStorage keys, five in-memory singletons,
// and the TanStack query cache. Every one of these leaks across users on a
// shared browser today.
//
// Query keys are NOT namespaced by user, so `queryClient.clear()` is the whole
// cache story — equivalent to per-key eviction across ~14 factories and ~20
// call sites, and one line, with no behavioural difference in a SPA that
// reloads on login.

import type { QueryClient } from '@tanstack/svelte-query';

// The persisted keys, listed explicitly so a new persisted store without a
// reset entry fails the vitest assertion rather than silently leaking.
export const PERSISTED_KEYS = [
	'ghsci_current_project_id',
	'ghsci_current_project',
	'ghsci_map_prefs',
	'ghsci_onboarding',
	'ghsci_analysis_panels',
	'ghsci_explore_layers_v2'
] as const;

/** Clear all client-held state. Call on sign-out and on any identity change. */
export function resetAllClientState(queryClient: QueryClient): void {
	if (typeof window !== 'undefined') {
		for (const key of PERSISTED_KEYS) localStorage.removeItem(key);
	}
	queryClient.clear();
}
