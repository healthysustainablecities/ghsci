// The map: which rasters it draws and how, and what stands in for a missing one, on
// layer stubs; then the real MapLibre map (empty style: nothing leaves the
// machine) for what only it can show.
import '../../../../app.css';
import { Map as MlMap } from 'maplibre-gl';
import type { ComponentProps } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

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
import ProfileMapHarness from './ProfileMapHarness.svelte';
import { scaleColours } from '#lib/colours/index.js';
import { MAP_INK } from './profile.js';
import type { MapRaster } from './profileMap.js';
import { topicViews } from './topics.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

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
const [WALK, TEMPERATURE] = topicViews({
	metrics: [],
	figures: [
		{ slug: 'pop_pct_access_500m_fresh_food_market_score', value: 56 },
		{ slug: 'pop_urban_heat_land_surface_temp_c', value: 31 }
	],
	heatWindow: null,
	config: defaultProjectDraft(),
	outdated: false
}).map(({ measures }) => measures[0].map!);
const ready = (value: string | null, none: string | null = null): MapRaster => ({
	url: value,
	none,
	horizon: none ? 2000 : null,
	state: 'ready'
});
const props: ComponentProps<typeof ProfileMapHarness> = {
	projectId: 'p1',
	name: 'Parma',
	region,
	measure: WALK,
	raster: ready(url('distance'), url('none')),
	padding: { top: 10, left: 10, right: 10, bottom: 10 }
};
let status = 200;
const percentiles = [30, 32, 34, 36, 38, 40];
beforeEach(() => {
	status = 200;
	vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
		Response.json(status === 200 ? { percentiles } : { detail: 'gone' }, { status })
	);
});
afterEach(() => vi.restoreAllMocks());

const mount = (over: Partial<typeof props> = {}) =>
	render(ProfileMapHarness, { ...props, ...over });
const rasters = () =>
	[...document.querySelectorAll('[data-testid="value-raster"]')].map((el) =>
		JSON.parse(el.getAttribute('data-props')!)
	);

/** The rasters in sight: the next measure's load at no opacity. */
const seen = () => rasters().filter(({ opacity }) => opacity > 0);

test('draws the walk in fixed classes, and one past the search as the farthest', async () => {
	const screen = await mount();
	await expect.poll(() => rasters().length, { timeout: 10_000 }).toBe(2);
	const [none, walk] = rasters();
	expect(walk.url).toBe(url('distance'));
	expect(walk.scale.breaks).toEqual([500, 1000, 1500]);
	expect(walk.scale.colors).toEqual(scaleColours('access', 5, true).slice(0, 4));
	expect(none.url).toBe(url('none'));
	expect(none.scale).toMatchObject({
		breaks: [],
		colors: scaleColours('access', 5, true).slice(4)
	});
	// Under the study-area line, which stays readable over every square.
	expect(walk.beforeId).toBe('profile-region:casing');
	const legend = screen.getByTestId('profile-legend');
	for (const text of ['Walk to a food market', '<500 m', '≥1.5 km', '> 2 km'])
		await expect.element(legend.getByText(text)).toBeVisible();
});

test('a city where every square has a result draws no second raster', async () => {
	await mount({ raster: ready(url('distance')) });
	await expect.poll(() => rasters().length, { timeout: 10_000 }).toBe(1);
});

test('a city where no point reached the destination draws its no-result squares', async () => {
	const screen = await mount({ raster: ready(null, url('none')) });
	await expect.poll(() => rasters().length, { timeout: 10_000 }).toBe(1);
	expect(rasters()[0].url).toBe(url('none'));
	expect(screen.getByText(/not available for the current results/).query()).toBeNull();
});

test('temperature is classed by the values of its own raster', async () => {
	const screen = await mount({ measure: TEMPERATURE, raster: ready(url('lst')) });
	await expect.poll(() => rasters().length, { timeout: 10_000 }).toBe(1);
	expect(rasters()[0].scale.breaks).toEqual([32, 34, 36, 38]);
	await expect.element(screen.getByText('≥38')).toBeVisible();
	expect(screen.getByText(/no street/).query()).toBeNull();
});

test('a raster kept from an earlier visit waits for the server to say it stands', async () => {
	const raster = ready(url('distance'), url('none'));
	const screen = await mount({ raster: { ...raster, state: 'pending' } });
	await expect.poll(() => document.querySelector('canvas'), { timeout: 10_000 }).not.toBeNull();
	expect(rasters()).toEqual([]);
	await screen.rerender({ raster });
	await expect.poll(() => rasters().length).toBe(2);
});

test('another measure loads unseen, the one before it on the map until then', async () => {
	const screen = await mount({ raster: ready(url('distance')) });
	await expect
		.poll(() => seen().map((one) => one.url), { timeout: 10_000 })
		.toEqual([url('distance')]);
	// Its view is being read.
	await screen.rerender({ raster: { ...ready(null), state: 'pending' } });
	expect(seen().map((one) => one.url)).toEqual([url('distance')]);
	await screen.rerender({
		measure: TEMPERATURE,
		measureName: 'Land surface temperature',
		raster: ready(url('stop'))
	});
	await expect.poll(() => rasters().length).toBe(2);
	expect(seen().map((one) => one.url)).toEqual([url('distance')]);
	// Said over the map, by the name of what is chosen.
	const waiting = screen.getByText('Loading Land surface temperature…');
	await expect.element(waiting).toBeInTheDocument();
	// The legend stays with the map it is of.
	const legend = screen.getByTestId('profile-legend');
	await expect.element(legend).toMatchTextContent(/Walk to a food market/);
	document.querySelectorAll<HTMLElement>('[data-testid="value-raster"]')[1].click();
	await expect.element(legend).toMatchTextContent(/Land surface temperature/);
	await expect.poll(() => rasters().map((one) => one.url)).toEqual([url('stop')]);
	expect(seen()).toHaveLength(1);
	await expect.element(waiting).not.toBeInTheDocument();
});

test('a measure without a map takes the one before it away', async () => {
	const screen = await mount();
	await expect.poll(() => rasters().length, { timeout: 10_000 }).toBe(2);
	await screen.rerender({ measure: null, raster: ready(null) });
	await expect.poll(() => rasters().length).toBe(0);
	expect(document.querySelector('canvas')).not.toBeNull();
	expect(screen.getByTestId('profile-legend').query()).toBeNull();
});

test('has the controls of every map in the app, its label, and the credits', async () => {
	const screen = await mount({ credits: ['© Data makers'] });
	await expect
		.element(screen.getByRole('button', { name: 'Fit map to content' }), { timeout: 10_000 })
		.toBeVisible();
	await expect
		.poll(() => document.querySelector('canvas')!.getAttribute('aria-label'))
		.toBe('Map of Parma. Walk to a food market, in 5 classes.');
	await expect.poll(() => document.body.textContent).toContain('© Data makers');
	await expect.poll(() => document.body.textContent).toContain('Basemap credit');
	expect(document.querySelector('.maplibregl-ctrl-zoom-in')).not.toBeNull();
});

test('the names of the basemap are over the study-area line, and the pin over them', async () => {
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	await mount({ pin: { lon: 10.1, lat: 44.1 } });
	await expect
		.poll(() => (layer.mock.contexts[0] as MlMap | undefined)?.getLayersOrder(), {
			timeout: 10_000
		})
		.toEqual([
			'base',
			'profile-region:casing',
			'profile-region:line',
			'names',
			'profile-pin:circle'
		]);
});

test('a basemap that comes in over the map goes back under it', async () => {
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	await mount();
	const map = () => layer.mock.contexts[0] as MlMap;
	await expect.poll(() => map()?.getLayer('profile-region:line'), { timeout: 10_000 }).toBeTruthy();
	map().moveLayer('base');
	await expect
		.poll(() => map().getLayersOrder())
		.toEqual(['base', 'profile-region:casing', 'profile-region:line', 'names']);
});

test('zooms to the pin, with the button of the results map back to the whole area', async () => {
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	const screen = await mount();
	const map = () => layer.mock.contexts[0] as MlMap;
	await expect.poll(map, { timeout: 10_000 }).toBeTruthy();
	const back = screen.getByRole('button', { name: 'Fit map to content' });
	const city = map().getZoom();

	await screen.rerender({ pin: { lon: 10.1, lat: 44.1 } });
	await expect.poll(() => map().getZoom(), { timeout: 10_000 }).toBeCloseTo(14.5);
	expect(map().getCenter().lng).toBeCloseTo(10.1);
	await expect.poll(() => rasters().map(({ opacity }) => opacity)).toEqual([0.6, 0.6]);

	await back.click();
	await expect.poll(() => map().getZoom(), { timeout: 10_000 }).toBeCloseTo(city);
	expect(rasters().map(({ opacity }) => opacity)).toEqual([1, 1]);
	await expect.element(back).toBeVisible();

	await screen.rerender({ pin: null });
	expect(map().getZoom()).toBeCloseTo(city);
});

test('an address outside the study area does not take the map there', async () => {
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	await mount({ pin: { lon: 2.35, lat: 48.85 } });
	const map = () => layer.mock.contexts[0] as MlMap;
	await expect.poll(map, { timeout: 10_000 }).toBeTruthy();
	expect(map().getCenter().lng).toBeCloseTo(10.1);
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

test('without its raster a line of text stands in for the legend, over the study area', async () => {
	const screen = await mount({ raster: ready(null) });
	await expect
		.element(screen.getByText('This map is not available for the current results.'))
		.toBeVisible();
	await expect.poll(() => document.querySelector('canvas'), { timeout: 10_000 }).not.toBeNull();
	expect(rasters()).toEqual([]);
	await screen.rerender({ raster: { ...ready(null), state: 'busy' } });
	await expect.element(screen.getByText(/cannot be read while the run/)).toBeVisible();
});

test('a raster the server no longer has is a missing one', async () => {
	status = 404;
	const screen = await mount();
	await expect.element(screen.getByText(/not available for the current results/)).toBeVisible();
	expect(rasters()).toEqual([]);
});
