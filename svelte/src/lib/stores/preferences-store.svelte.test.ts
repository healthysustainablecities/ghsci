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

	it('setZoomScaling toggles and persists', () => {
		store = new PreferencesStore();
		store.setZoomScaling(false);
		expect(store.prefs.zoomScaling).toBe(false);
		expect(stored().zoomScaling).toBe(false);
		store.setZoomScaling(true);
		expect(stored().zoomScaling).toBe(true);
	});

	it('setPalette persists the choropleth palette id', () => {
		store = new PreferencesStore();
		store.setPalette('magma');
		expect(store.prefs.palette).toBe('magma');
		expect(stored().palette).toBe('magma');
	});

	it('defaults palette to viridis for a stored blob without one, and carries an explicit one', () => {
		localStorage.setItem(KEY, JSON.stringify({ zoomScaling: true, layers: {} }));
		expect(new PreferencesStore().prefs.palette).toBe('viridis');

		localStorage.setItem(KEY, JSON.stringify({ zoomScaling: true, palette: 'turbo', layers: {} }));
		expect(new PreferencesStore().prefs.palette).toBe('turbo');
	});

	it('clearLayerStyle removes one key and drops the entry when empty', () => {
		store = new PreferencesStore();
		store.setLayerStyle('poi', { color: '#ff0000', size: 8 });

		store.clearLayerStyle('poi', 'color');
		expect(plain(store.prefs.layers.poi)).toEqual({ size: 8 });

		store.clearLayerStyle('poi', 'size');
		expect(store.prefs.layers.poi).toBeUndefined();
		expect(stored().layers).toEqual({});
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

	it('migrates a legacy blob: layerColors → layers.*.color, drops old global scalars', () => {
		localStorage.setItem(
			KEY,
			JSON.stringify({
				lineWidth: 3, // legacy global — dropped
				pointSize: 7, // legacy global — dropped
				fillOpacity: 0.5, // legacy global — dropped
				zoomScaling: false,
				layerColors: { region: '#abcdef', poi: '#112233' }
			})
		);
		store = new PreferencesStore();
		expect(store.prefs.zoomScaling).toBe(false);
		expect(plain(store.prefs.layers)).toEqual({
			region: { color: '#abcdef' },
			poi: { color: '#112233' }
		});
		// no legacy global keys leak into the model
		expect('lineWidth' in store.prefs).toBe(false);
	});

	it('loads a current-shape blob unchanged', () => {
		localStorage.setItem(
			KEY,
			JSON.stringify({ zoomScaling: true, layers: { region: { size: 4, color: '#abcdef' } } })
		);
		store = new PreferencesStore();
		expect(plain(store.prefs.layers.region)).toEqual({ size: 4, color: '#abcdef' });
	});
});
