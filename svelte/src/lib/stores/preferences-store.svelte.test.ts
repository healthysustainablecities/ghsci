import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { PreferencesStore } from './preferences.svelte';

const KEY = 'ghsci_map_prefs';

// Persistence is synchronous write-through (every mutator calls `persist()`), so
// these tests assert localStorage immediately after a mutation — no `flushSync`,
// no effect scheduling. The module singleton has no autosave effect to neutralize.

/** Plain (non-proxy) copy for structural comparison. */
const plain = (p: unknown) => JSON.parse(JSON.stringify(p));
const stored = () => JSON.parse(localStorage.getItem(KEY)!);

describe('PreferencesStore', () => {
	let store: PreferencesStore;

	beforeEach(() => localStorage.clear());
	afterEach(() => localStorage.clear());

	it('starts at defaults when nothing is stored', () => {
		store = new PreferencesStore();
		expect(plain(store.prefs)).toEqual({ layers: {} });
	});

	it('setLayerStyle merges per-key and persists synchronously', () => {
		store = new PreferencesStore();
		store.setLayerStyle('region', { size: 4 });
		store.setLayerStyle('region', { color: '#abcdef' });
		expect(plain(store.prefs.layers.region)).toEqual({ size: 4, color: '#abcdef' });
		expect(stored().layers.region).toEqual({ size: 4, color: '#abcdef' });
	});

	it('reads the layers of a stored blob, and nothing an older version kept there', () => {
		const layers = { region: { size: 4, color: '#abcdef' } };
		const old = { zoomScaling: false, mapColours: 'magma', classification: { classes: 7 } };
		localStorage.setItem(KEY, JSON.stringify({ ...old, layers }));
		expect(plain(new PreferencesStore().prefs)).toEqual({ layers });
	});

	it('resetLayer reverts one layer, reset() reverts everything', () => {
		store = new PreferencesStore();
		store.setLayerStyle('region', { size: 5 });
		store.setLayerStyle('network', { color: '#000000' });

		store.resetLayer('region');
		expect(store.prefs.layers.region).toBeUndefined();
		expect(plain(store.prefs.layers.network)).toEqual({ color: '#000000' });

		store.reset();
		expect(plain(store.prefs)).toEqual({ layers: {} });
		expect(stored()).toEqual({ layers: {} });
	});

	it('loads the defaults from a blob that is not one', () => {
		for (const broken of ['"magma"', '7', '[]', 'null']) {
			localStorage.setItem(KEY, broken);
			expect(plain(new PreferencesStore().prefs)).toEqual({ layers: {} });
		}
	});
});
