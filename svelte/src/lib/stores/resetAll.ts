// Wipe every scrap of the previous user's state on an identity change
// (21_MULTI_USER.md §9.3) — five localStorage keys, every app-wide mutable
// singleton, and the TanStack query cache. Every one of these can otherwise
// retain the previous user's state on a shared browser.
//
// Query keys are NOT namespaced by user, so `queryClient.clear()` is the whole
// cache story — equivalent to per-key eviction across ~14 factories and ~20
// call sites, and one line, with no behavioural difference in a SPA that
// reloads on login.

import type { QueryClient } from '@tanstack/svelte-query';
import { recentMfa } from '#lib/admin/recentMfa.svelte.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';
import { onboardingStore } from './onboarding.svelte';
import { prefsStore } from './preferences.svelte';
import { projectStore } from './project.svelte';

// The ACCOUNT-SCOPED persisted keys, listed explicitly so a new persisted store
// without a reset entry fails the vitest assertion rather than silently leaking
// one user's data to the next.
//
// Device-level chrome is deliberately NOT listed and deliberately survives sign-
// out: `ghsci_theme` (light/dark appearance) and the language choice
// (`ghsci_ui_language`, also saved on the account) carry no user data, and wiping them would reset the browser's look on every
// sign-out of a shared machine.
export const PERSISTED_KEYS = [
	'ghsci_current_project_id',
	'ghsci_current_project',
	'ghsci_map_prefs',
	'ghsci_onboarding',
	'ghsci_explore_layers_v2',
	'ghsci_explore_top_surface_v1',
	'ghsci_explore_hidden_categories_v1'
] as const;

/** Per-project keys (`<prefix><project id>:<indicator>`) holding the access
 *  distance a user chose on the map. One per project, so they are removed by
 *  prefix instead of being listed. */
export const ACCESS_THRESHOLD_PREFIX = 'ghsci:access-threshold:';

/** Distinguish the first observation from a real anonymous ↔ user transition.
 * `null` cannot be the sentinel: it is itself the anonymous identity, and using
 * it as both made every null → user login skip the reset. A separate flag marks
 * "nothing observed yet" instead.
 *
 * `undefined` means the identity is NOT KNOWN YET — `/me` is still outstanding.
 * It is ignored entirely rather than treated as anonymous. Every page load
 * starts there and resolves to the signed-in user a moment later, and reading
 * that as anonymous → user made a plain reload look like an identity change:
 * the signed-in user's own project, preferences, panels and query cache were
 * wiped on every refresh, and the first-run welcome dialog reappeared each time.
 */
export class IdentityBoundaryTracker {
	#previous: string | null = null;
	#observed = false;

	changed(identity: string | null | undefined): boolean {
		if (identity === undefined) return false;
		if (!this.#observed) {
			this.#observed = true;
			this.#previous = identity;
			return false;
		}
		const changed = identity !== this.#previous;
		this.#previous = identity;
		return changed;
	}
}

/** Clear all client-held state. Call on sign-out and on any identity change. */
export function resetAllClientState(queryClient: QueryClient): void {
	// Reset live runes before removing persistence. Some reset methods persist
	// their defaults; deleting all keys afterwards guarantees sign-out leaves no
	// account-scoped browser record while mounted components immediately observe
	// safe defaults.
	projectStore.close();
	prefsStore.reset();
	onboardingStore.reset();
	workflowActivity.clear();
	recentMfa.reset();
	if (typeof window !== 'undefined') {
		for (const key of PERSISTED_KEYS) localStorage.removeItem(key);
		for (const key of Object.keys(localStorage)) {
			if (key.startsWith(ACCESS_THRESHOLD_PREFIX)) localStorage.removeItem(key);
		}
	}
	queryClient.clear();
}
