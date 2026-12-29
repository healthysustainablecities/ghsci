import { describe, expect, it, vi } from 'vitest';
import { recentMfa } from '#lib/admin/recentMfa.svelte.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';
import { onboardingStore } from './onboarding.svelte';
import { prefsStore } from './preferences.svelte';
import { projectStore } from './project.svelte';
import { saveHiddenCategories, saveTopSurface } from './exploreLayerVisibility';
import { IdentityBoundaryTracker, PERSISTED_KEYS, resetAllClientState } from './resetAll';

describe('resetAllClientState', () => {
	it('treats anonymous to authenticated as a real identity boundary', () => {
		const tracker = new IdentityBoundaryTracker();
		expect(tracker.changed(null)).toBe(false); // initial observation only
		expect(tracker.changed('user-a')).toBe(true);
		expect(tracker.changed('user-a')).toBe(false);
		expect(tracker.changed(null)).toBe(true);
		expect(tracker.changed('user-b')).toBe(true);
	});

	it('does not mistake hydration for an identity change', () => {
		// Every page load starts with `/me` outstanding and resolves to the
		// signed-in user a moment later. Reporting that as anonymous → user wiped
		// the user's OWN project, preferences, panels and query cache on every
		// refresh, and re-showed the first-run welcome dialog each time.
		const tracker = new IdentityBoundaryTracker();
		expect(tracker.changed(undefined)).toBe(false); // /me outstanding
		expect(tracker.changed('user-a')).toBe(false); // ...resolved: same session
		expect(tracker.changed('user-a')).toBe(false);
	});

	it('still resets when a signed-in user signs out and another signs in', () => {
		// The case the unknown-state guard must not swallow.
		const tracker = new IdentityBoundaryTracker();
		expect(tracker.changed(undefined)).toBe(false);
		expect(tracker.changed('user-a')).toBe(false);
		expect(tracker.changed(null)).toBe(true); // signed out
		expect(tracker.changed('user-b')).toBe(true); // someone else signed in
	});

	it('resets on a login that begins from a genuinely anonymous page load', () => {
		const tracker = new IdentityBoundaryTracker();
		expect(tracker.changed(undefined)).toBe(false); // /me outstanding
		expect(tracker.changed(null)).toBe(false); // ...resolved: nobody signed in
		expect(tracker.changed('user-a')).toBe(true); // signing in is a boundary
	});

	it('clears every persisted key and the query cache', () => {
		for (const key of PERSISTED_KEYS) localStorage.setItem(key, 'leaked');
		localStorage.setItem('unrelated', 'keep');
		localStorage.setItem('ghsci_theme', '"light"');
		const queryClient = { clear: vi.fn() };

		resetAllClientState(queryClient as never);

		for (const key of PERSISTED_KEYS) expect(localStorage.getItem(key)).toBeNull();
		// Keys outside the reset list are left alone: non-`ghsci_*` keys, and
		// device-level `ghsci_*` chrome. The theme is the browser's appearance, not
		// the user's data — resetting it would relight the app on every sign-out.
		expect(localStorage.getItem('unrelated')).toBe('keep');
		expect(localStorage.getItem('ghsci_theme')).toBe('"light"');
		expect(queryClient.clear).toHaveBeenCalledOnce();
	});

	it('leaves nothing of the previous user’s projects in the browser', () => {
		saveTopSurface('previous-users-project', 'heat_lst');
		saveHiddenCategories('previous-users-project', { poi: ['bar'] });

		resetAllClientState({ clear: vi.fn() } as never);

		const left = Object.keys(localStorage).filter((key) =>
			localStorage.getItem(key)!.includes('previous-users-project')
		);
		expect(left).toEqual([]);
	});

	it('forgets the access distances the previous user chose, per project', () => {
		// Written by `createAccessController` under a per-project key, so no fixed
		// list can name them: the key itself carries the previous user's project id.
		localStorage.setItem(
			'ghsci:access-threshold:previous-users-project:sp_access_fresh_food',
			'800'
		);
		localStorage.setItem('unrelated', 'keep');

		resetAllClientState({ clear: vi.fn() } as never);

		expect(Object.keys(localStorage).filter((k) => k.includes('previous-users-project'))).toEqual(
			[]
		);
		expect(localStorage.getItem('unrelated')).toBe('keep');
		localStorage.removeItem('unrelated');
	});

	it('resets every app-wide mutable singleton at the identity boundary', () => {
		projectStore.id = 'previous-users-project';
		prefsStore.setLayerStyle('poi', { size: 9 });
		onboardingStore.analysisTourSeen = true;
		workflowActivity.state = { status: 'running', phases: [] } as never;
		recentMfa.open = true;
		recentMfa.error = 'previous user error';

		resetAllClientState({ clear: vi.fn() } as never);

		expect(projectStore.id).toBe('');
		expect(prefsStore.prefs.layers).toEqual({});
		expect(onboardingStore.analysisTourSeen).toBe(false);
		expect(workflowActivity.state).toBeNull();
		expect(recentMfa.open).toBe(false);
		expect(recentMfa.error).toBeNull();
	});

	it('pins the full key list so a new persisted store without a reset entry is caught', () => {
		// If a store adds an ACCOUNT-SCOPED `ghsci_*` localStorage key, it MUST be
		// added here too or it leaks across users on a shared browser (§9.3). This
		// hardcoded list is the forcing function. Device-level chrome (`ghsci_theme`)
		// is the documented exception — see the comment on PERSISTED_KEYS, and the
		// survives-reset assertion above.
		expect([...PERSISTED_KEYS].sort()).toEqual([
			'ghsci_current_project',
			'ghsci_current_project_id',
			'ghsci_explore_hidden_categories_v1',
			'ghsci_explore_layers_v2',
			'ghsci_explore_top_surface_v1',
			'ghsci_map_prefs',
			'ghsci_onboarding',
			'ghsci_open_topics_v1'
		]);
	});
});
