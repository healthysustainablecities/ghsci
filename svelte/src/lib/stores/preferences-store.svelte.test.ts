import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { DEFAULT_PREFS } from '#lib/components/layers/paint.js';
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
		expect(plain(store.prefs)).toEqual(DEFAULT_PREFS);
	});

	it('setLayerStyle merges per-key and persists synchronously', () => {
		store = new PreferencesStore();
		store.setLayerStyle('region', { size: 4 });
		store.setLayerStyle('region', { color: '#abcdef' });
		expect(plain(store.prefs.layers.region)).toEqual({ size: 4, color: '#abcdef' });
		expect(stored().layers.region).toEqual({ size: 4, color: '#abcdef' });
	});

	it('setZoomScaling and setMapColours persist', () => {
		store = new PreferencesStore();
		store.setZoomScaling(false);
		expect(store.prefs.zoomScaling).toBe(false);
		expect(stored().zoomScaling).toBe(false);
		store.setZoomScaling(true);
		expect(stored().zoomScaling).toBe(true);
		store.setMapColours('magma');
		expect(store.prefs.mapColours).toBe('magma');
		expect(stored().mapColours).toBe('magma');
	});

	it('loads a current-shape blob, and colours by topic without a choice', () => {
		localStorage.setItem(KEY, JSON.stringify({ zoomScaling: true, layers: {} }));
		expect(new PreferencesStore().prefs.mapColours).toBe('topic');

		const layers = { region: { size: 4, color: '#abcdef' } };
		localStorage.setItem(KEY, JSON.stringify({ zoomScaling: true, mapColours: 'magma', layers }));
		const { prefs } = new PreferencesStore();
		expect(prefs.mapColours).toBe('magma');
		expect(plain(prefs.layers)).toEqual(layers);
	});

	it('resetLayer reverts one layer, reset() reverts everything', () => {
		store = new PreferencesStore();
		store.setLayerStyle('region', { size: 5 });
		store.setLayerStyle('network', { color: '#000000' });

		store.resetLayer('region');
		expect(store.prefs.layers.region).toBeUndefined();
		expect(plain(store.prefs.layers.network)).toEqual({ color: '#000000' });

		store.reset();
		expect(plain(store.prefs)).toEqual(DEFAULT_PREFS);
		expect(stored()).toEqual(DEFAULT_PREFS);
	});

	it('starts on colours by topic once, keeping the other settings', () => {
		// `palette` cannot tell a choice of Viridis from its old default.
		localStorage.setItem(KEY, JSON.stringify({ palette: 'viridis', zoomScaling: false }));
		expect(plain(new PreferencesStore().prefs)).toEqual({ ...DEFAULT_PREFS, zoomScaling: false });
	});

	it('loads the defaults from a blob that is not one', () => {
		for (const broken of ['"magma"', '7', '[]', 'null']) {
			localStorage.setItem(KEY, broken);
			expect(plain(new PreferencesStore().prefs)).toEqual(DEFAULT_PREFS);
		}
	});
});
