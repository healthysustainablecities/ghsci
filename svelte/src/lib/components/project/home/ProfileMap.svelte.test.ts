// The map: which rasters it draws and how, and what stands in for a missing one, on
// layer stubs; then the real MapLibre map (empty style: nothing leaves the
// machine) for what only it can show.
import { MAP_DEFAULTS } from '#lib/components/map/mapDefaults.js';
import '../../../../app.css';
import { Map as MlMap } from 'maplibre-gl';
import type { ComponentProps } from 'svelte';
import { render } from 'vitest-browser-svelte';
import { onTestFinished, afterEach, beforeEach, expect, test, vi } from 'vitest';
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
import ProfileMapHarness from './ProfileMapHarness.svelte';
import { walkingLegend, walkingScale } from '#lib/choropleth/index.js';
import { scaleColours } from '#lib/colours/index.js';
import { MAP_INK } from '#lib/components/map/basemap.js';
import type { MapRaster } from './profileMap.js';
import { metricsOf } from '#lib/test/topics.js';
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
const FIGURES = [
	{ slug: 'pop_pct_access_500m_fresh_food_market_score', value: 56 },
	{ slug: 'pop_pct_nh_population_density_meets_threshold', value: 88 },
	{ slug: 'pop_urban_heat_land_surface_temp_c', value: 31 }
];
const [WALK, DENSITY, TEMPERATURE] = topicViews({
	metrics: metricsOf(FIGURES.map(({ slug }) => slug)),
	figures: FIGURES,
	heatWindow: null,
	config: defaultProjectDraft(),
	outdated: false
}).map(({ measures }) => measures[0].map!);
/** Squares and residents of a walk's six classes, up to 2 km. */
const TALLY = {
	breaks: walkingScale(2000).breaks,
	cells: [10, 20, 30, 20, 10, 10],
	population: [50, 20, 10, 10, 5, 5]
};
const walkTo = (horizon_m: number) => ({
	scale: walkingScale(horizon_m),
	legend: walkingLegend({ destination: 'food market', horizon_m })
});
const known = (value: string | null, over: Partial<MapRaster> = {}): MapRaster => ({
	url: value,
	none: null,
	own: null,
	tally: null,
	resultSetId: null,
	state: 'ready',
	...over
});
const ready = (value: string | null, none: string | null = null): MapRaster =>
	known(value, {
		none,
		own: walkTo(2000),
		tally: TALLY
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

/** The legend's table, a row per class: its range and its shares. */
const table = () =>
	[...document.querySelectorAll('[data-testid="profile-legend"] tbody tr')].map((row) =>
		[...row.querySelectorAll('th > span > span[aria-hidden="true"]:nth-child(2), td')].map((cell) =>
			cell.textContent!.trim()
		)
	);
const columns = () =>
	[...document.querySelectorAll('[data-testid="profile-legend"] thead th')].map((cell) =>
		cell.textContent!.trim()
	);

/** The rasters in sight: the next measure's load at no opacity. */
const seen = () => rasters().filter(({ opacity }) => opacity > 0);

test('draws the walk in the classes of Analysis, and one past the search in the last', async () => {
	const screen = await mount();
	await expect.poll(() => rasters().length, { timeout: 10_000 }).toBe(2);
	const [none, walk] = rasters();
	expect(walk.url).toBe(url('distance'));
	expect(walk.scale).toEqual(walkingScale(2000));
	expect(none.url).toBe(url('none'));
	expect(none.scale).toMatchObject({
		breaks: [],
		colors: scaleColours('access', 6, true).slice(5)
	});
	// Under the study-area line, which stays readable over every square.
	expect(walk.beforeId).toBe('profile-region:casing');

	// No class of its own for the squares past the search: they are counted in the last.
	const legend = screen.getByTestId('profile-legend');
	await expect.element(legend.getByText('Walking distance (km)')).toBeVisible();
	await expect.poll(table).toEqual([
		['0–0.25 km', '10%', '50%'],
		['0.25–0.5 km', '20%', '20%'],
		['0.5–1 km', '30%', '10%'],
		['1–1.5 km', '20%', '10%'],
		['1.5–2 km', '10%', '5%'],
		['>2 km', '10%', '5%']
	]);
	await legend.getByRole('button', { name: 'Classes' }).click();
	await expect.element(legend.getByText('Walk to the nearest food market')).toBeVisible();
	await expect
		.element(legend.getByText('Uncoloured squares have no street points to measure from.'))
		.toBeVisible();
	expect(legend.getByText(/the search limit/).query()).toBeNull();
	await legend.getByRole('button', { name: /^About/ }).click();
	await expect.element(screen.getByText(/The middle walking distance/)).toBeVisible();
});

test('on a phone the legend is one line under the map, before and after it is read', async () => {
	const [width, height] = [window.innerWidth, window.innerHeight];
	onTestFinished(() => page.viewport(width, height));
	await page.viewport(375, 812);
	const screen = await mount({ wide: false, raster: { ...ready(null), state: 'pending' } });
	const legend = screen.getByTestId('profile-legend');
	await expect.element(legend.getByText('Walking distance (km)')).toBeVisible();
	// The row and the line over it.
	const high = () => legend.element().getBoundingClientRect().height;
	expect(high()).toBe(45);
	await screen.rerender({ raster: ready(url('distance')) });
	const row = legend.getByRole('button', { name: 'Walking distance (km)' });
	await expect.element(row).toHaveAttribute('aria-expanded', 'false');
	expect(high()).toBe(45);
	expect(legend.getByRole('button').elements()).toHaveLength(1);
	await expect.element(legend.getByTestId('legend-line')).toBeVisible();
	await row.click();
	// Open, the full bar is under the row: the colours once.
	await expect.element(legend.getByTestId('legend-line')).not.toBeInTheDocument();
	await expect.element(legend.getByText('Walk to the nearest food market')).toBeVisible();
	await expect.element(legend.getByText(/The middle walking distance/)).toBeVisible();
	expect(high()).toBeGreaterThan(200);
});

test('a search past the last limit is said with the classes', async () => {
	const raster = known(url('distance'), { own: walkTo(3000) });
	const screen = await mount({ raster });
	await screen.getByRole('button', { name: 'Classes' }).click();
	await expect
		.element(screen.getByText('>2 km includes squares farther than 3 km, the search limit.'))
		.toBeVisible();
});

test('open over a short map, the classes scroll under the address search', async () => {
	const { innerWidth: width, innerHeight: height } = window;
	await page.viewport(800, 288);
	document.body.style.cssText = 'margin:0;position:relative;height:288px';
	try {
		const screen = await mount({});
		await screen.getByRole('button', { name: 'Classes' }).click();
		const legend = screen.getByTestId('profile-legend').element();
		// The search is 40 px high, 12 px from the top.
		expect(legend.getBoundingClientRect().top).toBeGreaterThanOrEqual(52);
		expect(legend.scrollHeight).toBeGreaterThan(legend.clientHeight);
		await screen.getByRole('button', { name: 'Classes' }).click();
		expect(legend.scrollHeight).toBe(legend.clientHeight);
	} finally {
		document.body.style.cssText = '';
		await page.viewport(width, height);
	}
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
	const screen = await mount({ measure: TEMPERATURE, raster: known(url('lst')) });
	await expect.poll(() => rasters().length, { timeout: 10_000 }).toBe(1);
	expect(rasters()[0].scale.breaks).toEqual([32, 34, 36, 38]);
	// An input layer: nothing is counted, and no column stands empty.
	await expect.poll(columns).toEqual(['Value']);
	expect(table()[0]).toEqual(['30.0–32.0']);
	await screen.getByRole('button', { name: 'Classes' }).click();
	expect(screen.getByText(/no street/).query()).toBeNull();
});

test('a grid result has its squares and residents counted at the limits of its map', async () => {
	const asked: URL[] = [];
	vi.mocked(fetch).mockImplementation(async (input) => {
		const at = new URL(input instanceof Request ? input.url : String(input), location.href);
		if (!at.pathname.endsWith('/values')) return Response.json({ percentiles });
		asked.push(at);
		return Response.json({
			result_set_id: 'rs-1',
			breaks: [32, 34, 36, 38],
			cells: [4, 3, 2, 1, 0],
			population: [10, 20, 30, 40, 0]
		});
	});
	const screen = await mount({
		measure: DENSITY,
		raster: known(url('density'), { resultSetId: 'rs-1' })
	});
	await expect.poll(table, { timeout: 10_000 }).toEqual([
		['30–32', '40%', '10%'],
		['32–34', '30%', '20%'],
		['34–36', '20%', '30%'],
		['36–38', '10%', '40%'],
		['38–40', '0%', '0%']
	]);
	expect(asked).toHaveLength(1);
	expect(asked[0].pathname).toBe('/api/v1/projects/p1/indicator-results/rs-1/values');
	expect(asked[0].searchParams.getAll('breaks')).toEqual(['32', '34', '36', '38']);
	await expect.element(screen.getByText('Benchmark 5,700: no square reaches it')).toBeVisible();
	await screen.getByRole('button', { name: 'Classes' }).click();
	await expect.element(screen.getByText(/no street points/)).toBeVisible();
});

test('the bar has every limit, in short as on Analysis, and the table each in full', async () => {
	vi.mocked(fetch).mockImplementation(async () =>
		Response.json({ percentiles: [0, 2000, 4000, 6000, 8000, 10_000] })
	);
	await mount({ measure: DENSITY, raster: known(url('density')) });
	await expect.poll(table, { timeout: 10_000 }).toHaveLength(5);
	expect(
		[...document.querySelectorAll('[data-legend-limit]')].map((one) => one.textContent!.trim())
	).toEqual(['0', '2k', '4k', '6k', '8k', '10k']);
	expect(table().slice(0, 2)).toEqual([['0–2,000'], ['2,000–4,000']]);
});

test('counts that cannot be read leave the limits alone', async () => {
	const raster = known(url('density'), { resultSetId: 'rs-1' });
	await mount({ measure: DENSITY, raster });
	await expect.poll(table, { timeout: 10_000 }).toHaveLength(5);
	await expect.poll(columns).toEqual(['Value']);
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
		raster: known(url('stop'))
	});
	await expect.poll(() => rasters().length).toBe(2);
	expect(seen().map((one) => one.url)).toEqual([url('distance')]);
	// Said over the map, by the name of what is chosen.
	const waiting = screen.getByText('Loading Land surface temperature…');
	await expect.element(waiting).toBeInTheDocument();
	// The legend stays with the map it is of.
	const legend = screen.getByTestId('profile-legend');
	await expect.element(legend).toMatchTextContent(/Walking distance \(km\)/);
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
	// Wide, with a mouse: a phone's map has no zoom buttons.
	const [width, height] = [window.innerWidth, window.innerHeight];
	onTestFinished(() => page.viewport(width, height));
	await page.viewport(1280, 800);
	const screen = await mount({ credits: ['© Data makers'] });
	await expect
		.element(screen.getByRole('button', { name: 'Fit map to content' }), { timeout: 10_000 })
		.toBeVisible();
	await expect
		.poll(() => document.querySelector('canvas')!.getAttribute('aria-label'))
		.toBe('Map of Parma. Walk to the nearest food market, in 6 classes.');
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
	expect(rasters().map(({ opacity }) => opacity)).toEqual([
		MAP_DEFAULTS.layerOpacity,
		MAP_DEFAULTS.layerOpacity
	]);
	await expect.element(back).toBeVisible();

	await screen.rerender({ pin: null });
	expect(map().getZoom()).toBeCloseTo(city);
});

test('at the pin, room taken from the map moves the pin to the middle of the rest', async () => {
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	const pin = { lon: 10.1, lat: 44.1 };
	const screen = await mount({ pin });
	const map = () => layer.mock.contexts[0] as MlMap;
	await expect.poll(() => map()?.getZoom(), { timeout: 10_000 }).toBeCloseTo(14.5);
	const { clientWidth: width, clientHeight: height } = map().getContainer();
	const at = () => map().project([pin.lon, pin.lat]);
	await expect.poll(() => at().x).toBeCloseTo(width / 2, 0);

	const padding = { top: 10, left: 110, right: 10, bottom: 60 };
	await screen.rerender({ padding });
	await expect.poll(() => at().x).toBeCloseTo(width / 2 + 50, 0);
	await expect.poll(() => at().y).toBeCloseTo(height / 2 - 25, 0);

	// The same room, said again, moves nothing; nor does any, once the reader moved the map.
	const fit = vi.spyOn(MlMap.prototype, 'fitBounds');
	const toPin = vi.spyOn(MlMap.prototype, 'easeTo');
	await screen.rerender({ padding: { ...padding } });
	map().fire('movestart', { originalEvent: new MouseEvent('mousedown') });
	await screen.rerender({ padding: { ...padding, left: 10 } });
	expect(fit).not.toHaveBeenCalled();
	expect(toPin).not.toHaveBeenCalled();
	// The button gives the map back, to the whole area: room no longer matters.
	await screen.getByRole('button', { name: 'Fit map to content' }).click();
	expect(fit).toHaveBeenCalledTimes(1);
	await screen.rerender({ padding });
	expect(fit).toHaveBeenCalledTimes(1);
});

test('on a phone a sheet over the legend holds its place, and the pin is centred over the sheet', async () => {
	const [width, height] = [window.innerWidth, window.innerHeight];
	onTestFinished(() => page.viewport(width, height));
	await page.viewport(375, 812);
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	const pin = { lon: 10.1, lat: 44.1 };
	const screen = await mount({ wide: false });
	const legend = screen.getByTestId('profile-legend');
	await expect.element(legend.getByRole('button')).toBeVisible();
	const box = legend.element().parentElement!;
	const map = () => layer.mock.contexts[0] as MlMap;
	await expect.poll(map, { timeout: 10_000 }).toBeTruthy();
	const before = map().getContainer().clientHeight;

	const bottom = Math.round(box.clientHeight * 0.4);
	await screen.rerender({ pin, answered: true, padding: { top: 72, left: 16, right: 56, bottom } });
	// Nothing to reach under the sheet, and the map keeps its size.
	await expect.element(legend).toHaveAttribute('inert');
	expect(map().getContainer().clientHeight).toBe(before);
	await expect
		.poll(() => map().project([pin.lon, pin.lat]).y, { timeout: 10_000 })
		.toBeCloseTo((72 + box.clientHeight - bottom) / 2, 0);
	await screen.rerender({ pin: null, answered: false });
	await expect.element(legend).not.toHaveAttribute('inert');
	await expect.element(legend.getByRole('button')).toBeVisible();
});

for (const [name, size, open] of [
	['the legend open on a phone', 375, true],
	['the taller legend of a narrow window with a mouse', 700, false]
] as const) {
	test(`an answer over the legend: ${name}`, async () => {
		const [width, height] = [window.innerWidth, window.innerHeight];
		onTestFinished(() => page.viewport(width, height));
		await page.viewport(size, 812);
		const layer = vi.spyOn(MlMap.prototype, 'addLayer');
		const screen = await mount({ wide: false });
		const legend = screen.getByTestId('profile-legend');
		await expect.element(legend.getByRole('button').first()).toBeVisible();
		if (open) await legend.getByRole('button').first().click();
		const high = () => legend.element().getBoundingClientRect().height;
		await expect.poll(high).toBeGreaterThan(62);
		const map = () => layer.mock.contexts[0] as MlMap;
		await expect.poll(map, { timeout: 10_000 }).toBeTruthy();
		const before = map().getContainer().clientHeight;
		const was = high();
		await screen.rerender({
			answered: true,
			padding: { top: 72, left: 16, right: 56, bottom: 300 }
		});
		await expect.element(legend).toHaveAttribute('inert');
		// Open, it closes: none of it shows over a short answer. The map has what it gives back.
		if (open) await expect.poll(high).toBeLessThan(62);
		const kept = () => before + Math.round(was - high());
		await expect.poll(() => map().getContainer().clientHeight).toBe(kept());
		// The map's credit stands over what the sheet takes of the map, above the legend.
		const box = map().getContainer();
		const corner = box.querySelector('.maplibregl-ctrl-bottom-right')!;
		const lift = () => box.getBoundingClientRect().bottom - corner.getBoundingClientRect().bottom;
		await expect.poll(lift).toBeCloseTo(Math.max(300 - high(), 0), 0);
		await screen.rerender({ answered: false, padding: props.padding });
		await expect.element(legend).not.toHaveAttribute('inert');
		await expect.poll(lift).toBe(0);
		// It stays closed when the answer goes.
		expect(map().getContainer().clientHeight).toBe(kept());
	});
}

test("the map has no buttons while a phone's answer lists every walk", async () => {
	const screen = await mount({ wide: false });
	const fit = screen.getByRole('button', { name: 'Fit map to content' });
	await expect.element(fit, { timeout: 10_000 }).toBeVisible();
	await screen.rerender({ answered: true, bare: true });
	// Out of the page for a screen reader too.
	await expect.element(fit).not.toBeInTheDocument();
	await screen.rerender({ bare: false });
	await expect.element(fit).toBeVisible();
});

test('on a phone the map buttons stand between the top bar and the sheet, however high it is', async () => {
	const [width, height] = [window.innerWidth, window.innerHeight];
	// As high as under a finger, which the test browser has not.
	const touch = document.createElement('style');
	touch.textContent = '[aria-label="Map controls"] button { min-height: 44px; min-width: 44px }';
	document.head.append(touch);
	document.body.style.cssText = 'margin:0;position:relative;height:500px';
	onTestFinished(async () => {
		touch.remove();
		document.body.style.cssText = '';
		await page.viewport(width, height);
	});
	await page.viewport(375, 500);
	const screen = await mount({ wide: false });
	const fit = screen.getByRole('button', { name: 'Fit map to content' });
	await expect.element(fit, { timeout: 10_000 }).toBeVisible();
	// The sheet with its whole list open: 3/5 of the box, its most.
	const padding = { top: 72, left: 16, right: 56, bottom: 300 };
	await screen.rerender({ answered: true, padding });
	const controls = fit.element().closest('[aria-label="Map controls"]')!;
	const box = () => controls.getBoundingClientRect();
	expect(controls.querySelectorAll('button')).toHaveLength(2);
	expect(box().height).toBeGreaterThan(88);
	// The top bar ends at 58 px.
	expect(box().top).toBeGreaterThanOrEqual(58);
	expect(box().bottom).toBeLessThanOrEqual(500 - 300);
	const middle = box().top;
	await screen.rerender({ answered: false, padding: { ...padding, bottom: 24 } });
	await expect.poll(() => box().top).toBeGreaterThan(middle);
});

for (const [name, pin] of [
	['at its pin', { lon: 10.1, lat: 44.1 }],
	['outside the study area', { lon: 2.35, lat: 48.85 }],
	['none', null]
] as const) {
	test(`the city framed beside an answer (${name}) is framed at rest again when it goes`, async () => {
		const layer = vi.spyOn(MlMap.prototype, 'addLayer');
		const screen = await mount();
		const map = () => layer.mock.contexts[0] as MlMap;
		await expect.poll(() => map()?.getZoom(), { timeout: 10_000 }).toBeGreaterThan(5);
		const [zoom, lng] = [map().getZoom(), map().getCenter().lng];
		const beside = { ...props.padding, left: Math.round(map().getContainer().clientWidth / 2) };
		await screen.rerender({ pin, answered: true, padding: beside });
		await screen.getByRole('button', { name: 'Fit map to content' }).click();
		await expect.poll(() => map().getCenter().lng, { timeout: 10_000 }).toBeLessThan(lng - 0.01);
		await expect.poll(() => map().isMoving(), { timeout: 10_000 }).toBe(false);
		await screen.rerender({ pin: null, answered: false, padding: props.padding });
		await expect.poll(() => map().getZoom(), { timeout: 10_000 }).toBeCloseTo(zoom);
		await expect.poll(() => map().getCenter().lng).toBeCloseTo(lng);
	});
}

test('a map that comes after the answer is framed at rest when the answer goes', async () => {
	// The legend over the map, not under it: as it came it would resize the map, which
	// frames the city again.
	const [width, height] = [window.innerWidth, window.innerHeight];
	onTestFinished(() => page.viewport(width, height));
	await page.viewport(1280, 800);
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	const screen = await mount({ answered: true, padding: { ...props.padding, left: 150 } });
	const map = () => layer.mock.contexts[0] as MlMap;
	await expect.poll(() => map()?.getZoom(), { timeout: 10_000 }).toBeGreaterThan(5);
	expect(map().getCenter().lng).toBeLessThan(10.09);
	await screen.rerender({ answered: false, padding: props.padding });
	await expect.poll(() => map().getCenter().lng, { timeout: 10_000 }).toBeCloseTo(10.1);
});

test('the city framed beside an answer stays where the reader then moved it', async () => {
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	const screen = await mount();
	const map = () => layer.mock.contexts[0] as MlMap;
	await expect.poll(() => map()?.getZoom(), { timeout: 10_000 }).toBeGreaterThan(5);
	await screen.rerender({ answered: true, padding: { ...props.padding, left: 100 } });
	await screen.getByRole('button', { name: 'Fit map to content' }).click();
	map().fire('movestart', { originalEvent: new MouseEvent('mousedown') });
	const fit = vi.spyOn(MlMap.prototype, 'fitBounds');
	await screen.rerender({ answered: false, padding: props.padding });
	expect(fit).not.toHaveBeenCalled();
});

test('an address that is not found moves the map neither when said nor when cleared', async () => {
	const layer = vi.spyOn(MlMap.prototype, 'addLayer');
	const screen = await mount();
	await expect
		.poll(() => (layer.mock.contexts[0] as MlMap)?.getZoom(), { timeout: 10_000 })
		.toBeGreaterThan(5);
	const fit = vi.spyOn(MlMap.prototype, 'fitBounds');
	await screen.rerender({ answered: true, padding: { ...props.padding, left: 100 } });
	await screen.rerender({ answered: false, padding: props.padding });
	expect(fit).not.toHaveBeenCalled();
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
