// The grey under the data in the dark theme on the dark basemap, on a real MapLibre
// map: a style made here, with no tiles to ask for.
import { Map as MlMap, type StyleSpecification } from 'maplibre-gl';
import 'svelte-maplibre-gl/vite';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';
import { render } from 'vitest-browser-svelte';
// The map's height comes from Tailwind.
import '../../../app.css';
import { STUDY_AREA_GROUND_DARK } from '#lib/colours/index.js';
import { DARK_BASEMAP, OPENFREEMAP_STYLES } from '#lib/components/map/basemap.js';
import { themeStore } from '#lib/stores/theme.svelte.js';

const { context } = vi.hoisted(() => ({ context: { map: null as unknown } }));
vi.mock('svelte-maplibre-gl', async (importOriginal) => {
	const actual = await importOriginal<typeof import('svelte-maplibre-gl')>();
	// A map of this file's own where one is set, else the one of `BaseMap`.
	return { ...actual, getMapContext: () => (context.map ? context : actual.getMapContext()) };
});

import BaseMapHarness from './BaseMapHarness.svelte';
import StudyAreaGround from './StudyAreaGround.svelte';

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
const area = {
	type: 'FeatureCollection' as const,
	features: [
		{
			type: 'Feature' as const,
			properties: {},
			geometry: {
				type: 'Polygon' as const,
				coordinates: [
					[
						[0, 0],
						[1, 0],
						[1, 1],
						[0, 0]
					]
				]
			}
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

const order = () => map.getLayersOrder();
const WITHOUT = ['background', 'water', 'park', 'waterway', 'building', 'road', 'place'];
const WITH_GROUND = WITHOUT.toSpliced(1, 0, 'study-area-ground');
/** Drawn inside a `BaseMap` whose basemap is the dark one, or another. */
const ground = (props: { brightNames?: boolean } = {}, dark = true) =>
	render(StudyAreaGround, {
		props: { area, ...props },
		context: new Map([[DARK_BASEMAP, () => dark]])
	});
const lettering = () => map.getPaintProperty('place', 'text-color');

test('dark: a grey just over the background, under the water, the parks and the rest', async () => {
	themeStore.setMode('dark');
	await ground();
	await vi.waitFor(() => expect(map.getLayer('study-area-ground')).toBeDefined());
	map.addLayer({ id: 'data', type: 'background' });
	expect(order()).toEqual([...WITH_GROUND, 'data']);
	expect(map.getPaintProperty('study-area-ground', 'fill-color')).toBe(STUDY_AREA_GROUND_DARK);
	// Names are left to a map that letters them itself.
	expect(lettering()).toBe('#656565');
});

test('light: nothing is added', async () => {
	await ground({ brightNames: true });
	expect(order()).toEqual(WITHOUT);
	expect(lettering()).toBe('#656565');
});

test('dark theme on another basemap: nothing is added, and the names are its own', async () => {
	themeStore.setMode('dark');
	await ground({ brightNames: true }, false);
	expect(order()).toEqual(WITHOUT);
	expect(lettering()).toBe('#656565');
});

test('the names are brighter in the dark, and as they were after it', async () => {
	themeStore.setMode('dark');
	const paint = vi.spyOn(map, 'setPaintProperty');
	await ground({ brightNames: true });
	await vi.waitFor(() => expect(lettering()).toBe('#f8fafc'));
	// Of the names alone.
	expect(new Set(paint.mock.calls.map(([id]) => id))).toEqual(new Set(['place']));

	themeStore.setMode('light');
	await vi.waitFor(() => expect(map.getLayer('study-area-ground')).toBeUndefined());
	expect(lettering()).toBe('#656565');
});

test('a basemap loaded again gets the ground again, without the whole style read', async () => {
	themeStore.setMode('dark');
	const read = vi.spyOn(map, 'getStyle');
	await ground();
	await vi.waitFor(() => expect(map.getLayer('study-area-ground')).toBeDefined());
	map.setStyle(BASEMAP, { diff: false });
	await vi.waitFor(() => expect(order()).toEqual(WITH_GROUND));
	expect(read).not.toHaveBeenCalled();
});

test('a basemap picked from the menu takes the ground away, and the dark one brings it back', async () => {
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
		props: { area, onmap: (given: MlMap) => (shown = given) }
	});
	const pick = async (name: string) => {
		await page.getByRole('button', { name: 'Map display' }).click();
		await page.getByRole('menuitemradio', { name, exact: true }).click();
	};
	const has = () => shown?.getLayer('study-area-ground') !== undefined;
	const name = () => shown?.getPaintProperty('place', 'text-color');

	const background = () => shown?.getPaintProperty('background', 'background-color');

	await expect.poll(has).toBe(true);
	await expect.poll(name).toBe('#f8fafc');
	await pick('Positron');
	await expect.poll(background).toBe('#ffffff');
	await new Promise((resolve) => shown!.once('idle', resolve));
	expect(has()).toBe(false);
	expect(name()).toBe('#656565');
	await pick('Dark');
	await expect.poll(background).toBe('#000000');
	await expect.poll(has).toBe(true);
	await expect.poll(name).toBe('#f8fafc');

	await screen.unmount();
	target.remove();
});
