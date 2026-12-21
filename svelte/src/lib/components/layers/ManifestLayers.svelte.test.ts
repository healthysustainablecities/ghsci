import { QueryClient } from '@tanstack/svelte-query';
import { tick } from 'svelte';
import { SvelteMap } from 'svelte/reactivity';
import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

vi.mock('svelte-maplibre-gl', async () => {
	const stub = (await import('#lib/test/MapLayerStub.svelte')).default;
	return {
		RasterDEMTileSource: stub,
		ColorReliefLayer: stub,
		getMapContext: () => ({ map: null })
	};
});

import type { LayerManifestEntry } from '#lib/api/layers.js';
import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';
import Harness from '#lib/test/EditorQueryHarness.svelte';
import ManifestLayers from './ManifestLayers.svelte';

const URL = '/api/v1/projects/p/rasters/k.json';
const population = (raster_url: string | null) => ({
	id: 'population',
	type_slug: 'grid_cell',
	name: 'Population',
	role: 'input',
	theme: 'population',
	surface: true,
	transport: 'raster',
	count: 1,
	render_as: 'fill',
	color: '#000000',
	z_index: 0,
	minzoom: 0,
	cluster: false,
	default_visible: true,
	scenario_aware: false,
	choropleth_attribute: 'population_total',
	geojson_url: null,
	tile_url_template: null,
	raster_url,
	visible: true
});

beforeEach(() => {
	vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
		Response.json({
			vmin: 0,
			step: 1,
			rule: 'sum',
			crs: '+proj=longlat +datum=WGS84 +no_defs',
			transform: [0.01, 0, 10, 0, -0.01, 50],
			width: 100,
			height: 100,
			bounds: [10, 49, 11, 50],
			exact_zoom: 10,
			minzoom: 0,
			maxzoom: 12,
			percentiles: [0, 5, 10, 50, 100],
			tilejson: '3.0.0',
			tiles: ['/api/v1/projects/p/rasters/k/{z}/{x}/{y}.png'],
			tileSize: 256
		})
	);
});
afterEach(() => vi.restoreAllMocks());

test('a raster layer whose file is written mounts once its url arrives', async () => {
	// The manifest lists the layer before its file is on disk: no url, nothing drawn.
	const live = $state<{ projectId: string; layers: (LayerManifestEntry & { visible: boolean })[] }>(
		{ projectId: 'p', layers: [population(null) as never] }
	);
	render(Harness, {
		props: { client: new QueryClient(), editor: ManifestLayers as never, props: live }
	});
	const relief = () => document.querySelector('[data-layer$=":relief"]');
	await tick();
	expect(relief()).toBeNull();
	expect(fetch).not.toHaveBeenCalled();
	// The next manifest names the file.
	live.layers = [population(URL) as never];
	await vi.waitFor(() => expect(relief()).not.toBeNull());
	expect(relief()?.getAttribute('data-layer')).toContain(URL);
});

test("a raster layer answers the hover from its url on, before its TileJSON's classes", async () => {
	vi.mocked(fetch).mockImplementation(() => new Promise(() => {}));
	const hover = new SvelteMap<string, HoverLayer>();
	render(Harness, {
		props: {
			client: new QueryClient(),
			editor: ManifestLayers as never,
			props: { projectId: 'p', layers: [population(URL) as never], hover }
		}
	});
	await vi.waitFor(() => expect([...hover.keys()]).toEqual([`value-raster:${URL}:relief`]));
	// Its slot is the layer's own: every input raster has the same place to be drawn.
	expect([...hover.values()][0].slot).toBe('population');
});

test('two layers of one feature type both render', async () => {
	// Not surfaces: of those only the top one is drawn, and here both must be.
	const band = (id: string) => ({
		...population(`/api/v1/projects/p/rasters/${id}.json`),
		id,
		type_slug: 'landsat_hot_season',
		surface: false,
		choropleth_attribute: null
	});
	const hover = new SvelteMap<string, HoverLayer>();
	render(Harness, {
		props: {
			client: new QueryClient(),
			editor: ManifestLayers as never,
			props: { projectId: 'p', layers: [band('heat_lst'), band('heat_albedo')] as never, hover }
		}
	});
	await vi.waitFor(() =>
		expect(document.querySelectorAll('[data-layer$=":relief"]')).toHaveLength(2)
	);
	expect([...hover.values()].map((layer) => layer.slot)).toEqual(['heat_lst', 'heat_albedo']);
});
