// The grey under the data in the dark theme, on a real MapLibre map: a style made
// here, with no tiles to ask for.
import { Map as MlMap, type StyleSpecification } from 'maplibre-gl';
import 'svelte-maplibre-gl/vite';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { render } from 'vitest-browser-svelte';
import { STUDY_AREA_GROUND_DARK } from '#lib/colours/index.js';
import { themeStore } from '#lib/stores/theme.svelte.js';

const { context } = vi.hoisted(() => ({ context: { map: null as unknown } }));
vi.mock('svelte-maplibre-gl', () => ({ getMapContext: () => context }));

import StudyAreaGround from './StudyAreaGround.svelte';

const tiles = { source: 'base', minzoom: 22 } as const;
const BASEMAP: StyleSpecification = {
	version: 8,
	glyphs: '/no-glyphs/{fontstack}/{range}.pbf',
	sources: { base: { type: 'vector', tiles: ['/no-tiles/{z}/{x}/{y}'], minzoom: 22 } },
	layers: [
		{ id: 'background', type: 'background' },
		{ id: 'water', type: 'fill', 'source-layer': 'water', ...tiles },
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
const lettering = () => map.getPaintProperty('place', 'text-color');

test('dark: a grey under the roads, the names and the data, on the land', async () => {
	themeStore.setMode('dark');
	await render(StudyAreaGround, { area });
	await vi.waitFor(() => expect(map.getLayer('study-area-ground')).toBeDefined());
	map.addLayer({ id: 'data', type: 'background' });
	expect(order()).toEqual([
		'background',
		'water',
		'study-area-ground',
		'building',
		'road',
		'place',
		'data'
	]);
	expect(map.getPaintProperty('study-area-ground', 'fill-color')).toBe(STUDY_AREA_GROUND_DARK);
	// Names are left to a map that letters them itself.
	expect(lettering()).toBe('#656565');
});

test('light: nothing is added', async () => {
	await render(StudyAreaGround, { area, brightNames: true });
	expect(order()).toEqual(['background', 'water', 'building', 'road', 'place']);
	expect(lettering()).toBe('#656565');
});

test('the names are brighter in the dark, and as they were after it', async () => {
	themeStore.setMode('dark');
	const paint = vi.spyOn(map, 'setPaintProperty');
	await render(StudyAreaGround, { area, brightNames: true });
	await vi.waitFor(() => expect(lettering()).toBe('#f8fafc'));
	// Of the names alone.
	expect(new Set(paint.mock.calls.map(([id]) => id))).toEqual(new Set(['place']));

	themeStore.setMode('light');
	await vi.waitFor(() => expect(map.getLayer('study-area-ground')).toBeUndefined());
	expect(lettering()).toBe('#656565');
});

test('another basemap gets the ground again', async () => {
	themeStore.setMode('dark');
	await render(StudyAreaGround, { area });
	await vi.waitFor(() => expect(map.getLayer('study-area-ground')).toBeDefined());
	map.setStyle(BASEMAP, { diff: false });
	await vi.waitFor(() =>
		expect(order()).toEqual([
			'background',
			'water',
			'study-area-ground',
			'building',
			'road',
			'place'
		])
	);
});
