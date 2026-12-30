// The basemap's names in the dark theme on the dark basemap, on a real MapLibre map:
// a style made here, with no tiles to ask for.
import { Map as MlMap, type StyleSpecification } from 'maplibre-gl';
import 'svelte-maplibre-gl/vite';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
// The map's height comes from Tailwind.
import '../../../app.css';
import { DARK_BASEMAP, OPENFREEMAP_STYLES } from '#lib/components/map/basemap.js';
import { themeStore } from '#lib/stores/theme.svelte.js';

const { context } = vi.hoisted(() => ({ context: { map: null as unknown } }));
vi.mock('svelte-maplibre-gl', async (importOriginal) => {
	const actual = await importOriginal<typeof import('svelte-maplibre-gl')>();
	// A map of this file's own where one is set, else the one of `BaseMap`.
	return { ...actual, getMapContext: () => (context.map ? context : actual.getMapContext()) };
});

import BaseMapHarness from './BaseMapHarness.svelte';
import BasemapNames from './BasemapNames.svelte';

const tiles = { source: 'base', minzoom: 22 } as const;
const BASEMAP: StyleSpecification = {
	version: 8,
	glyphs: '/no-glyphs/{fontstack}/{range}.pbf',
	sources: { base: { type: 'vector', tiles: ['/no-tiles/{z}/{x}/{y}'], minzoom: 22 } },
	layers: [
		{ id: 'background', type: 'background' },
		{ id: 'water', type: 'fill', 'source-layer': 'water', ...tiles },
		{ id: 'park', type: 'fill', 'source-layer': 'landuse', ...tiles },
		{ id: 'waterway', type: 'line', 'source-layer': 'waterway', ...tiles },
		{ id: 'building', type: 'fill', 'source-layer': 'building', ...tiles },
		{ id: 'road', type: 'line', 'source-layer': 'transportation', ...tiles },
		{
			id: 'place',
			type: 'symbol',
			'source-layer': 'place',
			...tiles,
			paint: { 'text-color': '#656565' }
		}
	]
};
let map: MlMap;
let container: HTMLDivElement;
beforeEach(async () => {
	container = document.createElement('div');
	container.style.cssText = 'width: 200px; height: 200px';
	document.body.append(container);
	map = new MlMap({ container, style: BASEMAP, attributionControl: false });
	context.map = map;
	await map.once('style.load');
});
afterEach(() => {
	themeStore.setMode('light');
	map.remove();
	container.remove();
});

/** Drawn inside a `BaseMap` whose basemap is the dark one, or another. */
const names = (dark = true) =>
	render(BasemapNames, { context: new Map([[DARK_BASEMAP, () => dark]]) });
const lettering = () => map.getPaintProperty('place', 'text-color');

test("light: the names are the basemap's own", async () => {
	await names();
	expect(lettering()).toBe('#656565');
});

test('dark theme on another basemap: the names are its own', async () => {
	themeStore.setMode('dark');
	await names(false);
	expect(lettering()).toBe('#656565');
});

test('the names are brighter in the dark, and as they were after it', async () => {
	themeStore.setMode('dark');
	const paint = vi.spyOn(map, 'setPaintProperty');
	const layers = map.getLayersOrder();
	await names();
	await vi.waitFor(() => expect(lettering()).toBe('#f8fafc'));
	// Of the names alone, and no layer added.
	expect(new Set(paint.mock.calls.map(([id]) => id))).toEqual(new Set(['place']));
	expect(map.getLayersOrder()).toEqual(layers);

	themeStore.setMode('light');
	await vi.waitFor(() => expect(lettering()).toBe('#656565'));
});

test('a basemap loaded again gets its names brighter again, without the whole style read', async () => {
	themeStore.setMode('dark');
	const read = vi.spyOn(map, 'getStyle');
	await names();
	await vi.waitFor(() => expect(lettering()).toBe('#f8fafc'));
	map.setStyle(BASEMAP, { diff: false });
	await vi.waitFor(() => expect(lettering()).toBe('#f8fafc'));
	expect(read).not.toHaveBeenCalled();
});

test('a basemap picked from the menu gives the names back, and the dark one brightens them', async () => {
	context.map = null;
	themeStore.setMode('dark');
	// Every basemap is the style of this file, on a background of its own.
	const colour = (url: string) => (url.endsWith('/dark') ? '#000000' : '#ffffff');
	const real = window.fetch.bind(window);
	vi.spyOn(window, 'fetch').mockImplementation((input, init) => {
		const url = input instanceof Request ? input.url : String(input);
		return OPENFREEMAP_STYLES.some((style) => style.url === url)
			? Promise.resolve(
					Response.json({
						...BASEMAP,
						layers: [
							{ id: 'background', type: 'background', paint: { 'background-color': colour(url) } },
							...BASEMAP.layers.slice(1)
						]
					})
				)
			: real(input, init);
	});
	const target = document.createElement('div');
	target.style.cssText = 'width: 400px; height: 320px';
	document.body.append(target);
	let shown: MlMap | undefined;
	const screen = await render(BaseMapHarness, {
		target,
		props: { names: true, onmap: (given: MlMap) => (shown = given) }
	});
	const pick = async (name: string) => {
		await page.getByRole('button', { name: 'Map display' }).click();
		await page.getByRole('menuitemradio', { name, exact: true }).click();
	};
	const name = () => shown?.getPaintProperty('place', 'text-color');

	const background = () => shown?.getPaintProperty('background', 'background-color');

	await expect.poll(name).toBe('#f8fafc');
	await pick('Positron');
	await expect.poll(background).toBe('#ffffff');
	await new Promise((resolve) => shown!.once('idle', resolve));
	expect(name()).toBe('#656565');
	await pick('Dark');
	await expect.poll(background).toBe('#000000');
	await expect.poll(name).toBe('#f8fafc');

	await screen.unmount();
	target.remove();
});
