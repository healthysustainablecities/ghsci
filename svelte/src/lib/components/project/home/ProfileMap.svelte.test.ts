// The static map: which rasters it draws and how, and what stands in for a missing
// one, on layer stubs; then the real MapLibre map (empty style: nothing leaves the
// machine) for what only it can show.
import '../../../../app.css';
import { QueryClient } from '@tanstack/svelte-query';
import { Map as MlMap } from 'maplibre-gl';
import { createRawSnippet } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';

vi.mock('#lib/components/map/basemap.js', async (importOriginal) => {
	const actual = await importOriginal<typeof import('#lib/components/map/basemap.js')>();
	const credited = {
		version: 8,
		sources: {
			base: {
				type: 'geojson',
				data: { type: 'FeatureCollection', features: [] },
				attribution: 'Basemap credit'
			}
		},
		layers: [
			{ id: 'names', type: 'symbol', source: 'base' },
			{ id: 'base', type: 'line', source: 'base' }
		]
	};
	return {
		...actual,
		defaultBasemapStyleFor: () => ({ id: 'positron', label: '', url: credited as never })
	};
});
vi.mock('#lib/components/map/ValueRasterLayer.svelte', async () => ({
	default: (await import('#lib/test/ValueRasterStub.svelte')).default
}));

import { themeStore } from '#lib/stores/theme.svelte.js';
import Harness from '#lib/test/EditorQueryHarness.svelte';
import ProfileMap from './ProfileMap.svelte';
import ProfileMapHarness from './ProfileMapHarness.svelte';
import { MAP_INK, METRES_PER_MINUTE, MINUTE_BREAKS, MINUTE_RAMP } from './profile.js';

const region = {
	type: 'Polygon' as const,
	coordinates: [
		[
			[10, 44],
			[10.2, 44],
			[10.2, 44.2],
			[10, 44.2],
			[10, 44]
		]
	]
};
const url = (key: string) => `/api/v1/projects/p1/rasters/${key}.json`;
const props = {
	region,
	valueRaster: url('distance'),
	noResultRaster: url('none'),
	breaks: MINUTE_BREAKS.map((minute) => minute * METRES_PER_MINUTE),
	ramp: MINUTE_RAMP,
	alt: 'Map of walks in Parma',
	legend: createRawSnippet(() => ({ render: () => '<p>The legend</p>' })),
	class: 'h-80'
};
let status = 200;
beforeEach(() => {
	status = 200;
	vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
		Response.json(status === 200 ? {} : { detail: 'gone' }, { status })
	);
});
afterEach(() => vi.restoreAllMocks());

const mount = (over: Record<string, unknown> = {}) =>
	render(Harness, {
		props: {
			client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
			editor: ProfileMap as never,
			props: { ...props, ...over }
		}
	});
const rasters = () =>
	[...document.querySelectorAll('[data-testid="value-raster"]')].map((el) =>
		JSON.parse(el.getAttribute('data-props')!)
	);

test('draws the walk in fixed bands, and no route result in a colour of its own', async () => {
	const screen = await mount();
	await expect.poll(() => rasters().length, { timeout: 10_000 }).toBe(2);
	const [none, walk] = rasters();
	expect(walk.url).toBe(url('distance'));
	expect(walk.scale.breaks).toEqual([400, 800, 1200, 1600, 2000]);
	expect(walk.scale.colors).toEqual(MINUTE_RAMP);
	expect(none.url).toBe(url('none'));
	expect(none.scale).toMatchObject({ breaks: [], colors: [MAP_INK.light.noResult] });
	expect(MINUTE_RAMP).not.toContain(MAP_INK.light.noResult);
	// Under the study-area line, which stays readable over every square.
	expect(walk.beforeId).toBe('profile-region:line');
	await expect.element(screen.getByText('The legend')).toBeVisible();
});

test('a city where every square has a result draws no second raster', async () => {
	await mount({ noResultRaster: null });
	await expect.poll(() => rasters().length, { timeout: 10_000 }).toBe(1);
});

test('a city where no point reached the destination draws its no-result squares', async () => {
	const screen = await mount({ valueRaster: null });
	await expect.poll(() => rasters().length, { timeout: 10_000 }).toBe(1);
	expect(rasters()[0].url).toBe(url('none'));
	await expect.element(screen.getByText('The legend')).toBeVisible();
	expect(screen.getByText(/not available for the current results/).query()).toBeNull();
});

test('is a labelled picture, not a control, and keeps the basemap credit in view', async () => {
	const screen = await mount();
	await expect.element(screen.getByRole('img', { name: 'Map of walks in Parma' })).toBeVisible();
	await expect.element(screen.getByText('Basemap credit')).toBeVisible();
	const canvas = document.querySelector('canvas')!;
	await expect.poll(() => canvas.getAttribute('aria-hidden')).toBe('true');
	expect(canvas.hasAttribute('tabindex')).toBe(false);
	expect(document.querySelector('.maplibregl-interactive')).toBeNull();
	expect(screen.getByRole('button').query()).toBeNull();
});

test('on a phone what follows the map does not stretch it', async () => {
	await page.viewport(390, 844);
	const overlay = createRawSnippet(() => ({
		render: () => '<div style="height:300px">Card</div>'
	}));
	await mount({ overlay, class: 'min-h-80' });
	const figure = document.querySelector('figure')!;
	// As on the Overview: the map and the card in one cell of a grid.
	Object.assign(figure.parentElement!.style, { height: '900px' });
	await expect.poll(() => document.querySelector('canvas'), { timeout: 10_000 }).toBeTruthy();
	expect(figure.firstElementChild!.getBoundingClientRect().height).toBe(320);
	await page.viewport(1280, 800);
	expect(figure.getBoundingClientRect().height).toBe(900);
});

test('two maps on one page each draw their own rasters', async () => {
	await mount();
	await mount({ valueRaster: url('green'), noResultRaster: null, alt: 'Green' });
	await expect
		.poll(() => rasters().map((raster) => raster.url), { timeout: 10_000 })
		.toEqual([url('none'), url('distance'), url('green')]);
});

test('the names of the basemap are over the study-area line, and the pin over them', async () => {
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	await mount({ pin: { lon: 10.1, lat: 44.1 } });
	await expect
		.poll(() => (layer.mock.contexts[0] as MlMap | undefined)?.getLayersOrder(), {
			timeout: 10_000
		})
		.toEqual(['base', 'profile-region:line', 'names', 'profile-pin:circle']);
});

test('zooms to the pin, with the button of the results map back to the whole area', async () => {
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	const screen = await render(ProfileMapHarness, { props });
	const map = () => layer.mock.contexts[0] as MlMap;
	await expect.poll(map, { timeout: 10_000 }).toBeTruthy();
	const back = screen.getByRole('button', { name: 'Fit map to content' });
	expect(back.query()).toBeNull();
	const city = map().getZoom();

	await screen.rerender({ pin: { lon: 10.1, lat: 44.1 } });
	await expect.poll(() => map().getZoom(), { timeout: 10_000 }).toBeCloseTo(14.5);
	expect(map().getCenter().lng).toBeCloseTo(10.1);
	expect(rasters().map(({ opacity }) => opacity)).toEqual([0.6, 0.6]);

	await back.click();
	await expect.poll(() => map().getZoom(), { timeout: 10_000 }).toBeCloseTo(city);
	expect(rasters().map(({ opacity }) => opacity)).toEqual([1, 1]);
	await expect.element(back).toBeVisible();

	// Closed, the address takes the button with it.
	await screen.rerender({ pin: null });
	await expect.element(back).not.toBeInTheDocument();
});

test('an address outside the study area does not take the map there', async () => {
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	const screen = await mount({ pin: { lon: 2.35, lat: 48.85 } });
	const map = () => layer.mock.contexts[0] as MlMap;
	await expect.poll(map, { timeout: 10_000 }).toBeTruthy();
	expect(map().getCenter().lng).toBeCloseTo(10.1);
	expect(screen.getByRole('button').query()).toBeNull();
});

for (const theme of ['light', 'dark'] as const) {
	test(`the pin stands at its place, in the ${theme} map's ink`, async () => {
		vi.spyOn(themeStore, 'resolved', 'get').mockReturnValue(theme);
		const source = vi.spyOn(MlMap.prototype, 'addSource');
		const layer = vi.spyOn(MlMap.prototype, 'addLayer');
		await mount({ pin: { lon: 10.1, lat: 44.1 } });
		const added = () =>
			layer.mock.calls.map(([spec]) => spec).find(({ id }) => id === 'profile-pin:circle');
		await expect.poll(added, { timeout: 10_000 }).toBeTruthy();
		expect(added()).toMatchObject({
			paint: {
				'circle-color': MAP_INK[theme].pin,
				'circle-stroke-color': MAP_INK[theme].pinHalo
			}
		});
		expect(source.mock.calls.find(([id]) => id === 'profile-pin')?.[1]).toMatchObject({
			data: { features: [{ geometry: { type: 'Point', coordinates: [10.1, 44.1] } }] }
		});
	});
}

test('what goes over the map shows with it, and not without one', async () => {
	const overlay = createRawSnippet(() => ({ render: () => '<p>Over the map</p>' }));
	const screen = await mount({ overlay });
	await expect.element(screen.getByText('Over the map')).toBeVisible();
	await screen.unmount();
	const without = await mount({ overlay, valueRaster: null, noResultRaster: null });
	await expect.element(without.getByText(/not available for the current results/)).toBeVisible();
	expect(without.getByText('Over the map').query()).toBeNull();
});

test('the caller can say why there is no map', async () => {
	const screen = await mount({
		valueRaster: null,
		noResultRaster: null,
		missing: 'Wait for the run.'
	});
	await expect.element(screen.getByText('Wait for the run.')).toBeVisible();
	expect(screen.getByText(/not available for the current results/).query()).toBeNull();
});

test('without its raster a line of text stands in, with no empty frame', async () => {
	const screen = await mount({ valueRaster: null, noResultRaster: null });
	await expect
		.element(screen.getByText('This map is not available for the current results.'))
		.toBeVisible();
	expect(document.querySelector('canvas')).toBeNull();
	expect(screen.getByText('The legend').query()).toBeNull();
});

test('a raster the server no longer has is a missing one', async () => {
	status = 404;
	const screen = await mount();
	await expect.element(screen.getByText(/not available for the current results/)).toBeVisible();
});
