import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import baseline from '../../../../../../../tests/fixtures/project_config_schema_baseline.json';

const { post, answers, toast } = vi.hoisted(() => ({
	post: vi.fn(),
	answers: {} as Record<string, unknown>,
	toast: { success: vi.fn(), dismiss: vi.fn() }
}));
vi.mock('svelte-sonner', () => ({ toast }));
vi.mock('#lib/api/client.js', () => ({
	applyAuthStatus: vi.fn(),
	api: {
		POST: post,
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		GET: vi
			.fn()
			.mockImplementation((path: string) =>
				Promise.resolve({ data: answers[path], error: undefined, response: { status: 200 } })
			)
	}
}));
vi.mock('#lib/components/region/RegionMap.svelte', async () => ({
	default: (await import('#lib/test/RegionMapStub.svelte')).default
}));

import { problems } from '#lib/settings/draft.svelte.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { getLocale, overwriteGetLocale } from '#lib/paraglide/runtime.js';
import { applyGrid, defaultProjectDraft } from '#lib/stores/project/defaults.js';
import Harness from '../SettingsPageTestHarness.svelte';
import Page from './+page.svelte';

const TURIN = {
	display_name: 'Torino, Piemonte, Italia',
	osm_type: 'relation',
	osm_id: 44880,
	country_code: 'IT'
};
const LAS_PALMAS = {
	display_name: 'Las Palmas de Gran Canaria, Canarias, España',
	osm_type: 'relation',
	osm_id: 6543210,
	country_code: 'ES',
	place_type: 'administrative',
	area_sqkm: 63
};
const asRegion = (place: typeof TURIN) => ({
	kind: 'place' as const,
	query: place.display_name,
	country_code: place.country_code,
	osm_type: place.osm_type as 'relation',
	osm_id: place.osm_id,
	buffer_m: 1600
});
const summary = (extra: Record<string, unknown> = {}) => ({
	kind: 'place',
	crs: 'EPSG:4326',
	bbox: [-15.5, 28, -15.3, 28.2],
	centroid: [-15.4, 28.1],
	area_sqkm: 63,
	geometry_geojson: { type: 'Polygon', coordinates: [] },
	provenance: {},
	...extra
});
type Body = Record<string, unknown>;

/** What the server answers, each route in turn; `null` lets the usual answer stand. */
function answer(other: (path: string, body: Body) => unknown = () => null): void {
	post.mockImplementation((path: string, init?: { body?: Body }) => {
		const body = init?.body ?? {};
		const given = other(path, body);
		if (given) return Promise.resolve(given);
		if (path.endsWith('/place/search'))
			return Promise.resolve({ data: { candidates: [LAS_PALMAS], filtered_out: 0 } });
		if (path.endsWith('/place/resolve'))
			return Promise.resolve({
				data: summary({
					osm_type: 'relation',
					osm_id: LAS_PALMAS.osm_id,
					region: { ...asRegion(LAS_PALMAS), buffer_m: body.buffer_m ?? 1600 }
				})
			});
		return Promise.resolve({ data: summary() });
	});
}
const calls = (path: string) => post.mock.calls.filter(([asked]) => asked === path);
const PREVIEW = '/api/v1/regions/preview';
const RESOLVE = '/api/v1/regions/place/resolve';
const refusal = (detail: string) => ({
	data: undefined,
	error: { detail },
	response: { status: 400 }
});

const open = () =>
	render(Harness, {
		page: Page,
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});
type Screen = Awaited<ReturnType<typeof open>>;
async function pick(screen: Screen): Promise<void> {
	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');
	await screen.getByRole('option', { name: /Las Palmas de Gran Canaria/ }).click();
}
const region = () => projectStore.config.region;

beforeEach(() => {
	post.mockReset();
	toast.success.mockReset();
	problems.clear();
	answers['/api/v1/config/schema'] = baseline;
	answers['/api/v1/catalog/grids'] = {
		items: [
			{ name: 'g1_mollweide_100m', cell_size_m: 100, crs: 'ESRI:54009' },
			{ name: 'g1_mollweide_1000m', cell_size_m: 1000, crs: 'ESRI:54009' }
		]
	};
	answers['/api/v1/uploads/profiles'] = {
		region_boundary: { accept: '.geojson,.gpkg', max_size_bytes: 200_000_000 }
	};
	answer();
	const config = defaultProjectDraft();
	applyGrid(config, 'legacy_grid');
	projectStore.id = 'p1';
	projectStore.config = { ...config, name: 'Turin', country: { code: 'IT' } };
});

test('a place counts only once a result is picked, and brings its country', async () => {
	const screen = await open();
	await expect.element(screen.getByText('Needed before the next run.')).toBeVisible();
	await screen.getByPlaceholder(/search for a city/i).fill('las palmas');
	await expect.element(screen.getByText('Needed before the next run.')).toBeVisible();
	await screen.getByRole('option', { name: /Las Palmas de Gran Canaria/ }).click();
	await expect.poll(() => region()).toEqual(asRegion(LAS_PALMAS));
	expect(projectStore.config.country?.code).toBe('ES');
	await expect.element(screen.getByText('Needed before the next run.')).not.toBeInTheDocument();
	await expect.element(screen.getByText('63 km²')).toBeVisible();
});

test('a place still being looked up is waited for before all is said to be saved', async () => {
	let arrive: (value: unknown) => void = () => {};
	const held = new Promise((resolve) => (arrive = resolve));
	answer((path) => (path === RESOLVE ? held : null));
	const screen = await open();
	await pick(screen);
	await expect.poll(() => calls(RESOLVE).length).toBe(1);
	let done = false;
	const saved = projectStore.saved().then(() => (done = true));
	await new Promise((resolve) => setTimeout(resolve, 50));
	expect(done).toBe(false);
	arrive({
		data: summary({
			osm_type: 'relation',
			osm_id: LAS_PALMAS.osm_id,
			region: asRegion(LAS_PALMAS)
		})
	});
	await saved;
	expect(region().osm_id).toBe(LAS_PALMAS.osm_id);
});

test('a boundary the server refuses leaves the stored one, and says why', async () => {
	projectStore.config.region = asRegion(TURIN);
	answer((path) => (path === RESOLVE ? refusal('No boundary for this place.') : null));
	const screen = await open();
	await pick(screen);
	await expect.element(screen.getByText('No boundary for this place.')).toBeVisible();
	expect(region()).toEqual(asRegion(TURIN));
});

test('Restore brings back the boundary before, and its country', async () => {
	projectStore.config.region = asRegion(TURIN);
	const screen = await open();
	await pick(screen);
	await expect.poll(() => region().osm_id).toBe(LAS_PALMAS.osm_id);
	await expect.element(screen.getByText('Previously: Torino, Piemonte, Italia')).toBeVisible();
	await screen.getByRole('button', { name: 'Restore' }).click();
	expect(region()).toEqual(asRegion(TURIN));
	expect(projectStore.config.country?.code).toBe('IT');
	await expect.element(screen.getByRole('button', { name: 'Restore' })).not.toBeInTheDocument();
});

test('the first boundary of a project offers nothing to restore', async () => {
	const screen = await open();
	await pick(screen);
	await expect.poll(() => region().osm_id).toBe(LAS_PALMAS.osm_id);
	expect(screen.getByRole('button', { name: 'Restore' }).query()).toBeNull();
});

test.each([
	['10 45 11 46', { kind: 'bounds', bbox: [10, 45, 11, 46] }],
	['10, 45; 11, 46', { kind: 'bounds', bbox: [10, 45, 11, 46] }],
	[
		'POLYGON((0 0, 0 1, 1 1, 0 0))',
		{ kind: 'wkt', wkt: 'POLYGON((0 0, 0 1, 1 1, 0 0))', crs: 'EPSG:4326' }
	],
	[
		'{ "type": "Polygon", "coordinates": [] }',
		{ kind: 'geojson', geojson: { type: 'Polygon', coordinates: [] } }
	]
])('%s is a boundary', async (typed, stored) => {
	projectStore.config.region = { ...asRegion(TURIN), buffer_m: 500 };
	const screen = await open();
	await screen.getByRole('radio', { name: 'Coordinates or pasted text' }).click();
	await screen.getByRole('textbox', { name: 'Coordinates, WKT or GeoJSON' }).fill(typed);
	await screen.getByRole('button', { name: 'Use this area' }).click();
	// The buffer is the project's, whatever the boundary comes from.
	await expect.poll(() => region()).toEqual({ ...stored, buffer_m: 500 });
});

test.each([
	['11 45 10 46', /west and south/i],
	['10 45 11', /four corners/i],
	['{ not json', /does not parse/i]
])('%s is refused without asking the server', async (typed, said) => {
	const screen = await open();
	await screen.getByRole('radio', { name: 'Coordinates or pasted text' }).click();
	await screen.getByRole('textbox', { name: 'Coordinates, WKT or GeoJSON' }).fill(typed);
	await screen.getByRole('button', { name: 'Use this area' }).click();
	await expect.element(screen.getByText(said)).toBeVisible();
	expect(calls(PREVIEW)).toHaveLength(0);
});

test('a drawing on the map is a boundary', async () => {
	const screen = await open();
	await screen.getByRole('radio', { name: 'A drawing on the map' }).click();
	await screen.getByRole('button', { name: 'draw' }).click();
	await expect.poll(() => region().kind).toBe('geojson');
	// Still there to draw again.
	await expect.element(screen.getByRole('radio', { name: 'A drawing on the map' })).toBeChecked();
});

test('Restore tells two boundaries of the same kind apart', async () => {
	const before = {
		kind: 'geojson' as const,
		geojson: { type: 'Polygon', coordinates: [[[1, 1]]] },
		buffer_m: 1600
	};
	projectStore.config.region = before;
	const screen = await open();
	await screen.getByRole('radio', { name: 'Coordinates or pasted text' }).click();
	await screen
		.getByRole('textbox', { name: 'Coordinates, WKT or GeoJSON' })
		.fill('{ "type": "Polygon", "coordinates": [[[2, 2]]] }');
	await screen.getByRole('button', { name: 'Use this area' }).click();
	await screen.getByRole('button', { name: 'Restore' }).click();
	expect(region()).toEqual(before);
});

test('a buffer changed while a boundary is read is kept, and so by Restore', async () => {
	projectStore.config.region = asRegion(TURIN);
	let arrive: (value: unknown) => void = () => {};
	answer((path) => (path === RESOLVE ? new Promise((resolve) => (arrive = resolve)) : null));
	const screen = await open();
	await pick(screen);
	await expect.poll(() => calls(RESOLVE).length).toBe(1);
	await screen.getByRole('spinbutton', { name: 'Buffer around the study area' }).fill('800');
	arrive({
		data: summary({
			osm_type: 'relation',
			osm_id: LAS_PALMAS.osm_id,
			region: asRegion(LAS_PALMAS)
		})
	});
	await expect.poll(() => region().osm_id).toBe(LAS_PALMAS.osm_id);
	expect(region().buffer_m).toBe(800);
	await screen.getByRole('button', { name: 'Restore' }).click();
	expect(region()).toEqual({ ...asRegion(TURIN), buffer_m: 800 });
});

test('the buffer is changed without looking the place up again', async () => {
	projectStore.config.region = asRegion(TURIN);
	const screen = await open();
	await screen.getByRole('spinbutton', { name: 'Buffer around the study area' }).fill('800');
	expect(region().buffer_m).toBe(800);
	await expect.poll(() => calls(PREVIEW).length).toBeGreaterThan(0);
	expect(calls(RESOLVE)).toHaveLength(0);
});

test('a worldwide grid is chosen by its cell size, and the standard one comes back whole', async () => {
	const screen = await open();
	const grid = screen.getByRole('combobox', { name: 'Grid cell size' });
	await grid.selectOptions('1 km, worldwide grid');
	expect(projectStore.config.aggregation).toMatchObject({
		method: 'canonical',
		active_grid_name: 'g1_mollweide_1000m'
	});
	expect(projectStore.config.sample_points?.clip_to_grid_cells).toBe(false);
	await grid.selectOptions('100 m, standard grid');
	expect(projectStore.config.aggregation).toEqual({ method: 'legacy_grid' });
	expect(projectStore.config.sample_points?.clip_to_grid_cells).toBe(true);
});

test.each([
	[{ grid_cell_warning: 'too many cells' }, 'This grid is too fine for your region'],
	[{ estimated_grid_cells: 1234 }, 'About 1,234 cells in your region.'],
	[null, 'Cell count not checked']
])('the cells of a worldwide grid are counted: %o', async (counted, said) => {
	projectStore.config.region = asRegion(TURIN);
	applyGrid(projectStore.config, 'canonical');
	answer((path, body) =>
		path === PREVIEW && body.grid_size_m
			? counted
				? { data: summary(counted) }
				: refusal('boom')
			: null
	);
	const screen = await open();
	await expect.element(screen.getByText(said)).toBeVisible();
});

test('one of the earlier grids shows only to a project that is on it', async () => {
	projectStore.config.aggregation = { method: 'metric_regular', grid_size_m: 250 };
	const screen = await open();
	await expect
		.element(screen.getByRole('combobox', { name: 'Grid cell size' }))
		.toHaveValue('metric_regular');
	await screen
		.getByRole('combobox', { name: 'Grid cell size' })
		.selectOptions('100 m, standard grid');
	expect(screen.getByRole('option', { name: 'Earlier custom grid' }).query()).toBeNull();
});

test('the map projection takes a code, and says so when it is not one', async () => {
	const screen = await open();
	await screen.getByText('More options', { exact: true }).click();
	const field = screen.getByRole('textbox', { name: 'Map projection' });
	await field.fill('32632');
	expect(projectStore.config.metric_crs).toEqual({ id: 'EPSG:32632' });
	await field.fill('Rome');
	await expect.element(field).toHaveAttribute('aria-invalid', 'true');
	expect(projectStore.config.metric_crs).toEqual({ id: 'EPSG:32632' });
	await field.fill('');
	expect(projectStore.config.metric_crs).toBeNull();
});

test('the distance error can be accepted only once a projection is named', async () => {
	const screen = await open();
	await screen.getByText('More options', { exact: true }).click();
	const accept = screen.getByRole('switch', {
		name: "Accept this projection's distance error (up to 4 %)"
	});
	expect(accept.query()).toBeNull();
	await screen.getByRole('textbox', { name: 'Map projection' }).fill('5635');
	await accept.click();
	expect(projectStore.config.metric_crs).toEqual({ id: 'EPSG:5635', accept_distortion: true });
});

test('a list of grids that cannot be read says so, and keeps the grid of the project', async () => {
	delete answers['/api/v1/catalog/grids'];
	applyGrid(projectStore.config, 'canonical');
	const screen = await open();
	await expect
		.element(screen.getByText('The list of worldwide grids could not be loaded.'))
		.toBeVisible();
	await expect
		.element(screen.getByRole('combobox', { name: 'Grid cell size' }))
		.toHaveValue('g1_mollweide_100m');
	await expect.element(screen.getByRole('button', { name: 'Try again' })).toBeVisible();
});

test("a method that is not the grid's is listed, and goes back to it", async () => {
	projectStore.config.methodology = 'legacy_v0';
	const screen = await open();
	await screen.getByRole('button', { name: /Reset.*Method version/ }).click();
	expect(projectStore.config.methodology).toBe('legacy_v4_16');
	await expect.element(screen.getByText('Method version')).not.toBeInTheDocument();
});

test.each([
	{
		kind: 'bounds' as const,
		bbox: [-15.468, 28.05, -15.38, 28.18] as [number, number, number, number]
	},
	{ kind: 'wkt' as const, wkt: 'POLYGON((0 0, 0 1, 1 1, 0 0))', crs: 'EPSG:32628' },
	{ kind: 'geojson' as const, geojson: { type: 'Polygon', coordinates: [[[1.5, 1]]] } }
])('a boundary given as text is there to correct, in Spanish too: $kind', async (given) => {
	const locale = getLocale();
	overwriteGetLocale(() => 'es');
	try {
		projectStore.config.region = { ...given, buffer_m: 1600 };
		const screen = await open();
		await screen.getByRole('button', { name: 'Usar esta área' }).click();
		await expect.poll(() => toast.success.mock.calls.length).toBe(1);
		expect(region()).toEqual({ ...given, buffer_m: 1600 });
	} finally {
		overwriteGetLocale(() => locale);
	}
});

test('what is chosen while a boundary is read stays chosen', async () => {
	let arrive: (value: unknown) => void = () => {};
	answer((path) => (path === RESOLVE ? new Promise((resolve) => (arrive = resolve)) : null));
	const screen = await open();
	await pick(screen);
	await expect.poll(() => calls(RESOLVE).length).toBe(1);
	const file = screen.getByRole('radio', { name: 'A file' });
	await file.click();
	arrive({
		data: summary({
			osm_type: 'relation',
			osm_id: LAS_PALMAS.osm_id,
			region: asRegion(LAS_PALMAS)
		})
	});
	await expect.poll(() => region().osm_id).toBe(LAS_PALMAS.osm_id);
	await expect.element(file).toBeChecked();
});

test('Restore is not undone by a boundary still being read', async () => {
	projectStore.config.region = asRegion(TURIN);
	let arrive: (value: unknown) => void = () => {};
	const screen = await open();
	await pick(screen);
	await expect.element(screen.getByRole('button', { name: 'Restore' })).toBeVisible();
	answer((path) => (path === PREVIEW ? new Promise((resolve) => (arrive = resolve)) : null));
	await screen.getByRole('radio', { name: 'Coordinates or pasted text' }).click();
	await screen.getByRole('textbox', { name: 'Coordinates, WKT or GeoJSON' }).fill('10 45 11 46');
	await screen.getByRole('button', { name: 'Use this area' }).click();
	const late = arrive;
	await screen.getByRole('button', { name: 'Restore' }).click();
	late({ data: summary() });
	await new Promise((resolve) => setTimeout(resolve, 50));
	expect(region()).toEqual(asRegion(TURIN));
});

/** The projection check answers `said`; every other request as usual. */
const refuseProjection = (said: { code: string; detail: string; context?: Body }) =>
	answer((path, body) =>
		path === PREVIEW && body.buffer_crs
			? { data: undefined, error: said, response: { status: 400 } }
			: null
	);
const projected = () =>
	calls(PREVIEW)
		.map(([, init]) => init.body as Body)
		.filter((body) => body.buffer_crs != null);

test("shows the server's refusal under Map projection", async () => {
	projectStore.config.region = asRegion(TURIN);
	projectStore.config.metric_crs = { id: 'EPSG:5635' };
	refuseProjection({
		code: 'metric_crs_invalid',
		detail: 'the server sentence',
		context: { distance_error: 0.036, limit: 0.005, accepted_limit: 0.04 }
	});
	const screen = await open();
	await expect.element(screen.getByText(/wrong by up to 3\.6% \(limit 0\.5%\)/)).toBeVisible();
	expect(screen.getByText('the server sentence').query()).toBeNull();
	await expect
		.element(screen.getByRole('textbox', { name: 'Map projection' }))
		.toHaveAttribute('aria-invalid', 'true');
});

test('sends the exception with the projection', async () => {
	projectStore.config.region = asRegion(TURIN);
	projectStore.config.metric_crs = { id: 'EPSG:5635', accept_distortion: true };
	await open();
	await expect
		.poll(() => projected().at(-1)?.buffer_crs)
		.toEqual({ id: 'EPSG:5635', accept_distortion: true });
});

test('asks nothing when the projection is automatic', async () => {
	projectStore.config.region = asRegion(TURIN);
	projectStore.config.metric_crs = null;
	await open();
	await expect.poll(() => calls(PREVIEW).length).toBeGreaterThan(0);
	await new Promise((resolve) => setTimeout(resolve, 500));
	expect(projected()).toHaveLength(0);
});

test('asks nothing while there is no boundary', async () => {
	projectStore.config.metric_crs = { id: 'EPSG:5635' };
	await open();
	await new Promise((resolve) => setTimeout(resolve, 500));
	expect(projected()).toHaveLength(0);
});

test('the outline preview never carries the projection', async () => {
	projectStore.config.region = asRegion(TURIN);
	projectStore.config.metric_crs = { id: 'EPSG:5635' };
	await open();
	await expect.poll(() => projected().length).toBeGreaterThan(0);
	const outlines = calls(PREVIEW)
		.map(([, init]) => init.body as Body)
		.filter((body) => body.include_geometry);
	expect(outlines.length).toBeGreaterThan(0);
	for (const body of outlines) expect(body.buffer_crs).toBeUndefined();
});

test('a boundary problem is not shown as a projection problem', async () => {
	projectStore.config.region = asRegion(TURIN);
	projectStore.config.metric_crs = { id: 'EPSG:5635' };
	refuseProjection({ code: 'region_resolution_failed', detail: 'bad file' });
	const screen = await open();
	await expect.poll(() => projected().length).toBeGreaterThan(0);
	await new Promise((resolve) => setTimeout(resolve, 100));
	await screen.getByText(/^More options/).click();
	await expect
		.element(screen.getByRole('textbox', { name: 'Map projection' }))
		.not.toHaveAttribute('aria-invalid', 'true');
	expect(screen.getByText('bad file').query()).toBeNull();
});
