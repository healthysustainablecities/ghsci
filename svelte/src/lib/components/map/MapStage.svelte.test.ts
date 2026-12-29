// Which map the pages get: the one there is, or another (empty style: nothing leaves
// the machine).
import type { Map as MlMap } from 'maplibre-gl';
import { render } from 'vitest-browser-svelte';
import { afterEach, expect, test, vi } from 'vitest';

const basemap = vi.hoisted(() => ({ url: {} as unknown, id: 'positron' }));
vi.mock('./basemap', async (importOriginal) => ({
	...(await importOriginal<typeof import('./basemap')>()),
	defaultBasemapStyleFor: () => ({ id: basemap.id, label: '', url: basemap.url })
}));

import { themeStore } from '#lib/stores/theme.svelte.js';
import Harness from './MapStageHarness.svelte';

const EMPTY = { version: 8, sources: {}, layers: [] };
const container = () => document.querySelector<HTMLElement>('.maplibregl-map');
const canvas = () => document.querySelector('canvas.maplibregl-canvas');
const idle = () => expect.poll(() => container()?.dataset.idleCount).toBeDefined();
afterEach(() => vi.restoreAllMocks());

test('pages of one project have one map; another project has its own', async () => {
	basemap.url = EMPTY;
	const screen = await render(Harness, { page: 'overview', place: 'a' });
	await idle();
	const first = canvas();
	await screen.rerender({ page: 'analysis', place: 'a' });
	await screen.rerender({ page: null, place: 'a' });
	await screen.rerender({ page: 'overview', place: 'a' });
	expect(canvas()).toBe(first);
	await screen.rerender({ page: 'analysis', place: 'b' });
	await expect.poll(() => canvas() && canvas() !== first).toBe(true);
	expect(document.querySelectorAll('canvas.maplibregl-canvas')).toHaveLength(1);
});

test('a map whose basemap never came is not handed to the next page', async () => {
	vi.spyOn(console, 'warn').mockImplementation(() => {});
	basemap.url = `${location.origin}/no-such-style.json`;
	const screen = await render(Harness, { page: 'overview', place: 'a' });
	await expect.poll(canvas).not.toBeNull();
	const first = canvas();
	basemap.url = EMPTY;
	await screen.rerender({ page: 'analysis', place: 'a' });
	await expect.poll(() => canvas() && canvas() !== first).toBe(true);
	await idle();
});

test('a map that cannot be made says so, and can be asked for again', async () => {
	vi.spyOn(console, 'error').mockImplementation(() => {});
	basemap.url = EMPTY;
	const real = HTMLCanvasElement.prototype.getContext;
	const none = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
	const screen = await render(Harness, { page: 'overview', place: 'a' });
	const retry = screen.getByRole('button', { name: /try again|retry/i });
	await expect.element(retry).toBeVisible();
	none.mockRestore();
	expect(HTMLCanvasElement.prototype.getContext).toBe(real);
	await retry.click();
	await idle();
});

test('the ground stays from page to page, and the names are as each page has them', async () => {
	basemap.id = 'dark';
	basemap.url = {
		version: 8,
		glyphs: '/no-glyphs/{fontstack}/{range}.pbf',
		sources: { none: { type: 'geojson', data: { type: 'FeatureCollection', features: [] } } },
		layers: [
			{ id: 'background', type: 'background' },
			{ id: 'name', type: 'symbol', source: 'none', paint: { 'text-color': '#656565' } }
		]
	};
	themeStore.setMode('dark');
	const area = { type: 'FeatureCollection' as const, features: [] };
	let map: MlMap | undefined;
	const onmap = (given: MlMap) => (map = given);
	const screen = await render(Harness, { page: 'overview', place: 'a', area, onmap });
	const state = () => [
		map?.getLayersOrder().indexOf('study-area-ground'),
		map?.getPaintProperty('name', 'text-color')
	];
	await expect.poll(state).toEqual([1, '#656565']);
	await screen.rerender({ page: 'analysis', place: 'a' });
	await expect.poll(state).toEqual([1, '#f8fafc']);
	await screen.rerender({ page: 'overview', place: 'a' });
	await expect.poll(state).toEqual([1, '#656565']);
	themeStore.setMode('light');
});
