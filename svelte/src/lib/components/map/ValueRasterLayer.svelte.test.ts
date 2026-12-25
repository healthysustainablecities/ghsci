import { QueryClient } from '@tanstack/svelte-query';
import { SvelteMap } from 'svelte/reactivity';
import { render } from 'vitest-browser-svelte';
import { afterEach, beforeAll, beforeEach, expect, test, vi } from 'vitest';

const mapContext = vi.hoisted(() => ({ map: null as unknown }));

vi.mock('svelte-maplibre-gl', async () => {
	const stub = (await import('#lib/test/MapLayerStub.svelte')).default;
	return {
		RasterDEMTileSource: stub,
		ColorReliefLayer: stub,
		getMapContext: () => mapContext
	};
});

import type { ChoroplethScale } from '#lib/choropleth/index.js';
import type { HoverLayer, PlacedHit } from '#lib/components/map/featureHover.svelte.js';
import {
	loadProjection,
	classRunStops,
	codeOf,
	type RasterTileJson,
	tilePixel,
	valueOf
} from '#lib/map/valueRaster.js';
import Harness from '#lib/test/EditorQueryHarness.svelte';
import ValueRasterLayer from './ValueRasterLayer.svelte';

// A tile is encoded and decoded through the browser's image path (convertToBlob,
// createImageBitmap). Headless Chromium without a GPU, as on CI's hosted runners,
// takes over a second for it, past vi.waitFor's default.
const DECODE_WAIT = { timeout: 5_000 };

const TOP = 2 ** 24 - 1;
const tileJson = (key: string): RasterTileJson => ({
	vmin: 0,
	step: 100 / (TOP - 1),
	rule: 'mean',
	crs: '+proj=longlat +datum=WGS84 +no_defs',
	transform: [0.01, 0, 10, 0, -0.01, 50],
	width: 100,
	height: 100,
	bounds: [10, 49, 11, 50],
	exact_zoom: 10,
	minzoom: 0,
	maxzoom: 12,
	percentiles: [0, 50, 100],
	tilejson: '3.0.0',
	tiles: [`/api/v1/projects/p/rasters/${key}/{z}/{x}/{y}.png`],
	tileSize: 256
});
const urlOf = (key: string) => `/api/v1/projects/p/rasters/${key}.json`;
const scale: ChoroplethScale = {
	breaks: [25, 50],
	colors: ['#111111', '#222222', '#333333'],
	min: 0,
	max: 100
};

// The value the hover test paints its tile with.
const PAINTED = 42.5;
let requests: string[] = [];

async function pngOf(rgb: [number, number, number]): Promise<Blob> {
	const canvas = new OffscreenCanvas(256, 256);
	const context = canvas.getContext('2d')!;
	const pixels = context.createImageData(256, 256);
	for (let at = 0; at < pixels.data.length; at += 4) pixels.data.set([...rgb, 255], at);
	context.putImageData(pixels, 0, 0);
	return canvas.convertToBlob({ type: 'image/png' });
}

beforeEach(() => {
	requests = [];
	vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
		const url = String(input instanceof Request ? input.url : input);
		requests.push(url);
		const key = /rasters\/([^/.]+)\.json$/.exec(url)?.[1];
		if (key) return Response.json(tileJson(key));
		const code = codeOf(PAINTED, tileJson('a'));
		return new Response(await pngOf([code >> 16, (code >> 8) & 255, code & 255]), {
			headers: { 'content-type': 'image/png' }
		});
	});
});
afterEach(() => {
	vi.restoreAllMocks();
	mapContext.map = null;
});

// A `$state` object: the harness spreads it onto the layer, so a test changes the
// layer's props by assigning to it.
beforeAll(loadProjection);

const mount = (props: Record<string, unknown>) => {
	const live = $state<Record<string, unknown>>({ url: urlOf('a'), scale, ...props });
	render(Harness, {
		props: {
			client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
			editor: ValueRasterLayer as never,
			props: live
		}
	});
	return live;
};
const propsOf = (element: Element | null) =>
	JSON.parse(element?.getAttribute('data-props') ?? '{}');
const source = () =>
	document.querySelector('[data-layer^="value-raster"]:not([data-layer$=":relief"])');
const relief = () => document.querySelector('[data-layer$=":relief"]');

test('renders a raster-dem source with integer-code factors and tileSize 256', async () => {
	mount({});
	await vi.waitFor(() => expect(source()).not.toBeNull());
	expect(propsOf(source())).toEqual({
		tiles: [`${location.origin}/api/v1/projects/p/rasters/a/{z}/{x}/{y}.png`],
		minzoom: 0,
		maxzoom: 12,
		bounds: [10, 49, 11, 50],
		tileSize: 256,
		encoding: 'custom',
		redFactor: 65536,
		greenFactor: 256,
		blueFactor: 1,
		baseShift: 0
	});
});

test('color-relief uses nearest resampling and classRunStops', async () => {
	mount({ transparentBelow: 10, opacity: 0.5, beforeId: 'under' });
	await vi.waitFor(() => expect(relief()).not.toBeNull());
	const props = propsOf(relief());
	expect(props.beforeId).toBe('under');
	expect(props.layout).toEqual({ visibility: 'visible' });
	expect(props.paint).toEqual({
		'color-relief-color': classRunStops(scale, tileJson('a'), 10),
		// In sight from the start: it fades in once its tiles are there.
		'color-relief-opacity': 0,
		'color-relief-opacity-transition': { duration: 300 },
		resampling: 'nearest'
	});
});

test('a raster loaded unseen is shown at once', async () => {
	const live = mount({ opacity: 0 });
	await vi.waitFor(() => expect(relief()).not.toBeNull());
	live.opacity = 0.5;
	await vi.waitFor(() =>
		expect(propsOf(relief()).paint).toMatchObject({
			'color-relief-opacity': 0.5,
			'color-relief-opacity-transition': { duration: 0 }
		})
	);
});

test('new key re-creates source and layer', async () => {
	const live = mount({});
	await vi.waitFor(() => expect(relief()).not.toBeNull());
	const [first, firstRelief] = [source(), relief()];
	// New stops on the same key repaint the same layer.
	live.scale = { ...scale, colors: ['#000000', '#000000', '#ffffff'] };
	await vi.waitFor(() =>
		expect(propsOf(relief()).paint['color-relief-color']).toContain('#ffffff')
	);
	expect(source()).toBe(first);
	expect(relief()).toBe(firstRelief);
	// A new key is a new source and a new layer: never old tiles under new stops.
	live.url = urlOf('b');
	await vi.waitFor(() => expect(source()?.getAttribute('data-layer')).toContain('/b.json'));
	expect(first?.isConnected).toBe(false);
	expect(firstRelief?.isConnected).toBe(false);
	expect(propsOf(source()).tiles[0]).toContain('/rasters/b/');
});

test('hover reports the cell value at its centre', async () => {
	const hover = new SvelteMap<string, HoverLayer>();
	const tooltip = { fields: [{ key: 'v', label: 'Value' }] };
	mount({ hover, tooltip });
	await vi.waitFor(() => expect(relief()).not.toBeNull());
	const [layer] = hover.values();
	expect(layer.tooltip).toEqual(tooltip);
	// Cell row 30, col 40: west 10.40, north 49.70; its centre is 10.405, 49.695.
	const wake = vi.fn();
	expect(layer.at!([10.4071, 49.6912], wake)).toBeUndefined();
	await vi.waitFor(() => expect(wake).toHaveBeenCalled(), DECODE_WAIT);
	const { x, y } = tilePixel([10.405, 49.695], 12, 256);
	expect(requests).toContain(`${location.origin}/api/v1/projects/p/rasters/a/12/${x}/${y}.png`);
	const hit = layer.at!([10.4071, 49.6912], wake) as PlacedHit | null;
	expect(hit?.id).toBe(30 * 100 + 40);
	expect(hit?.properties.v).toBeCloseTo(valueOf(codeOf(PAINTED, tileJson('a')), tileJson('a'))!, 9);
	expect(hit?.outline).toHaveLength(5);
	expect(hit?.outline[0][0]).toBeCloseTo(10.4, 9);
	expect(hit?.outline[0][1]).toBeCloseTo(49.7, 9);
});

test('a cell left transparent reports nothing', async () => {
	const hover = new SvelteMap<string, HoverLayer>();
	mount({ hover, tooltip: { fields: [] }, transparentBelow: PAINTED + 1 });
	await vi.waitFor(() => expect(relief()).not.toBeNull());
	const [layer] = hover.values();
	// Another tile than the test above read: the cache keeps tiles between tests.
	const wake = vi.fn();
	expect(layer.at!([10.9071, 49.6912], wake)).toBeUndefined();
	await vi.waitFor(() => expect(wake).toHaveBeenCalled(), DECODE_WAIT);
	expect(layer.at!([10.9071, 49.6912], wake)).toBeNull();
});

test('it takes its place in the hover before its TileJSON is in, and leaves if that fails', async () => {
	let answer = (_response: Response) => {};
	vi.mocked(fetch).mockImplementation(() => new Promise((resolve) => (answer = resolve)));
	const hover = new SvelteMap<string, HoverLayer>();
	mount({ hover, tooltip: { fields: [] }, beforeId: 'mark' });
	await vi.waitFor(() => expect(hover.size).toBe(1));
	const [layer] = hover.values();
	expect(layer.beforeId).toBe('mark');
	expect(layer.at!([10.4071, 49.6912], () => {})).toBeUndefined();
	await vi.waitFor(() => expect(fetch).toHaveBeenCalled());
	answer(new Response('{}', { status: 404 }));
	await vi.waitFor(() => expect(hover.size).toBe(0));
});

test('a hidden layer takes no hover', async () => {
	const hover = new SvelteMap<string, HoverLayer>();
	mount({ hover, tooltip: { fields: [] }, visible: false });
	await vi.waitFor(() => expect(relief()).not.toBeNull());
	expect(propsOf(relief()).layout).toEqual({ visibility: 'none' });
	expect(hover.size).toBe(0);
});

// The map hands a raster the hover only while it is the one shown, so the update
// that takes a raster off the map can take its `hover` away first: its cleanup then
// read the prop as `undefined` and threw, which left the map's raster list dead, and
// after a run the map stayed empty until a reload. The cleanup leaves the hover it
// joined, whatever the prop reads by then.
test('a raster leaves the hover it joined, even once its hover prop is gone', async () => {
	const hover = new SvelteMap<string, HoverLayer>();
	let taken = false;
	const view = await render(Harness, {
		props: {
			client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
			editor: ValueRasterLayer as never,
			props: {
				url: urlOf('a'),
				scale,
				tooltip: { fields: [] },
				get hover() {
					return taken ? undefined : hover;
				}
			}
		}
	});
	await vi.waitFor(() => expect(hover.size).toBe(1));
	taken = true;
	await view.unmount();
	expect(hover.size).toBe(0);
});
