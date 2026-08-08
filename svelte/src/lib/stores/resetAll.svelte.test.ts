import { describe, expect, it, vi } from 'vitest';
import { PERSISTED_KEYS, resetAllClientState } from './resetAll';

describe('resetAllClientState', () => {
	it('clears every persisted key and the query cache', () => {
		for (const key of PERSISTED_KEYS) localStorage.setItem(key, 'leaked');
		localStorage.setItem('unrelated', 'keep');
		const queryClient = { clear: vi.fn() };

		resetAllClientState(queryClient as never);

		for (const key of PERSISTED_KEYS) expect(localStorage.getItem(key)).toBeNull();
		// Non-ghsci keys are left alone.
		expect(localStorage.getItem('unrelated')).toBe('keep');
		expect(queryClient.clear).toHaveBeenCalledOnce();
	});

	it('pins the full key list so a new persisted store without a reset entry is caught', () => {
		// If a store adds a `ghsci_*` localStorage key, it MUST be added here too
		// or it leaks across users on a shared browser (§9.3). This hardcoded list
		// is the forcing function.
		expect([...PERSISTED_KEYS].sort()).toEqual([
			'ghsci_analysis_panels',
			'ghsci_current_project',
			'ghsci_current_project_id',
			'ghsci_explore_layers_v2',
			'ghsci_map_prefs',
			'ghsci_onboarding'
		]);
	});
});
