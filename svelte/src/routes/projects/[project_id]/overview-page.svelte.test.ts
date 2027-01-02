import { render } from 'vitest-browser-svelte';
import { beforeAll, beforeEach, expect, onTestFinished, test, vi } from 'vitest';
import { page as screenPage, userEvent } from 'vitest/browser';
import '../../../app.css';
import { QueryClient } from '@tanstack/svelte-query';

// The Overview's seven-branch state machine had no test of its own — only the
// presentational components below it, fed hand-written `action` props. That gap is
// how the page drifted to "Run the analysis" while the workflow bar said "Run
// analysis", and how `incomplete` ended up called an update here and a first run
// there. This pins the label AND the href for every branch.

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: post, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));
vi.mock('#lib/components/project/home/ProfileMap.svelte', async () => ({
	default: (await import('#lib/test/ProfileMapStub.svelte')).default
}));

import { metricsOf } from '#lib/test/topics.js';
import Harness from './ProjectOverviewTestHarness.svelte';
import { currentRun } from '#lib/workflow/currentRun.svelte.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { FOUND } from '#lib/test/addressLookup.js';

/** The workspace of the generation `resultSet` names: its city results and its maps. */
const workspaceOf = (resultSet: string | null, rasters: Record<string, string> = {}) => ({
	city_indicators: { items: resultSet ? [{ slug: 'city', result_set_id: resultSet }] : [] },
	map_indicators: {
		items: Object.entries(resultSet ? rasters : {}).map(([slug, raster_url]) => ({
			slug,
			result_set_id: `${slug}-${resultSet}`,
			raster_url
		}))
	},
	reports: { status: 'absent', items: [] }
});

function wireGet(overallStatus: string) {
	get.mockImplementation((path: string) => {
		if (path.endsWith('/analysis/state')) {
			const comp = (status: string) => ({ status, run_id: null, reason_codes: [] });
			return Promise.resolve({
				data: {
					project_id: 'p1',
					map_layers: comp(overallStatus === 'current' ? 'current' : 'stale'),
					indicators: comp(overallStatus),
					results: comp(overallStatus),
					overall_status: overallStatus,
					reasons: [],
					active_run_id: null
				},
				error: undefined
			});
		}
		if (path.endsWith('/workflow-state')) return Promise.resolve({ data: null, error: undefined });
		if (path.endsWith('/layers')) {
			return Promise.resolve({
				data: {
					project_id: 'p1',
					scenario_id: null,
					version: 'h1',
					has_data: false,
					pipeline_running: false,
					compute_running: false,
					data_state: 'current',
					last_run: null,
					layers: []
				},
				error: undefined
			});
		}
		if (path.endsWith('/workspace')) return Promise.resolve({ data: workspaceOf(null) });
		// The indicator listing and the metric catalog both read `.items` only.
		return Promise.resolve({ data: { items: [] }, error: undefined });
	});
}

// The card stands over the map.
beforeAll(() => screenPage.viewport(1280, 800));

const cta = () => document.querySelector('[data-role="next-action"]') as HTMLAnchorElement | null;

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	post.mockReset();
	// The only POST this page makes by itself is /regions/preview — a read dressed as a
	// POST, because a region can be a whole geometry (the other is the address lookup). The hero formats `area_sqkm` from it.
	post.mockResolvedValue({
		data: {
			area_sqkm: 130.2,
			bbox: [7.6, 45.0, 7.7, 45.1],
			geometry_geojson: null,
			buffer_geojson: null
		},
		error: undefined
	});
	projectStore.id = 'p1';
	// Readiness-complete: country + a resolved region are the whole difference from
	// the draft defaults, and an incomplete project short-circuits to the setup
	// branch before any of the run branches can be reached.
	projectStore.config = {
		...projectStore.config,
		name: 'Test City',
		country: { code: 'IT' },
		region: {
			kind: 'place',
			query: 'Turin, Italy',
			country_code: 'IT',
			osm_type: 'relation',
			osm_id: 44880
		}
	};
});

function wireIndicatorCounts(overallStatus: string) {
	wireGet(overallStatus);
	const answer = get.getMockImplementation()!;
	get.mockImplementation((path: string) =>
		path.endsWith('/indicators')
			? Promise.resolve({
					data: { items: [], indicators_total: 38, indicators_computed: 36 },
					error: undefined
				})
			: answer(path)
	);
}

test('results up to date: the link counts indicators, not their outputs', async () => {
	wireIndicatorCounts('current');
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByRole('link', { name: '36 indicators' })).toBeInTheDocument();
});

// Run and Update are the top bar's, on every page: the card does not repeat them.
for (const status of ['missing', 'stale', 'incomplete']) {
	test(`${status} → the card names no run command`, async () => {
		wireGet(status);
		const screen = await render(Harness, { client: new QueryClient() });
		await expect.element(screen.getByTestId('project-state')).toBeInTheDocument();
		expect(cta()).toBeNull();
		expect(screen.getByRole('link', { name: /^(run|update) analysis$/i }).query()).toBeNull();
	});
}

test('current → the card links to the results, and runs nothing', async () => {
	wireGet('current');
	const screen = await render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByRole('link', { name: /^explore results$/i }))
		.toBeInTheDocument();
	expect(cta()?.getAttribute('href')).toMatch(/^\/projects\/p1\/analysis$/);
});

// The run is the top bar's to tell: the card adds neither a sentence nor a button.
test('a run in progress: no run sentence and no button of its own', async () => {
	wireGet('running');
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByRole('link', { name: 'Edit region' })).toBeInTheDocument();
	await expect.poll(() => screen.getByTestId('project-state').query()).toBeNull();
	expect(screen.getByText('Running the workflow').query()).toBeNull();
	expect(screen.getByRole('link', { name: /follow progress/i }).query()).toBeNull();
	expect(cta()).toBeNull();
});

test('an unconfigured project points at setup and never at a run', async () => {
	// Back to the draft defaults, i.e. 2 of 4 required sections.
	projectStore.config = { ...projectStore.config, country: null };
	wireGet('missing');
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByRole('link', { name: /continue setup/i })).toBeInTheDocument();
	expect(cta()?.getAttribute('href') ?? '').not.toContain('autorun');
});

// --- the city profile -------------------------------------------------------------

const square = (west: number) => ({
	type: 'Polygon',
	coordinates: [
		[
			[west, 45],
			[west + 0.1, 45],
			[west + 0.1, 45.1],
			[west, 45.1],
			[west, 45]
		]
	]
});
const TRANSIT = 'pop_pct_access_500m_pt_any_score';

const credit = (name: string, attribution: string, over = {}) => ({
	role: 'x',
	name,
	attribution,
	licence: 'CC-BY-4.0',
	licence_stated: true,
	licence_url: 'https://creativecommons.org/licenses/by/4.0/',
	notice: null,
	doi: null,
	url: 'https://example.org/data',
	...over
});
const CREDITS = [
	credit('Population <b>grid</b>', '© Population makers'),
	credit('Satellite inputs', 'Landsat 8, MODIS and WorldPop, by their makers', {
		licence: 'Several terms',
		licence_url: null,
		url: null,
		notice: 'Contains Copernicus data.'
	}),
	// Two timetables of one operator share their credit line.
	credit('Bus feed', '© Operator', { url: null }),
	credit('Tram feed', '© Operator', { url: null })
];

type Published = {
	/** The indicator listing can read the results. */
	listed?: () => boolean;
	workflow?: () => unknown;
	/** The access view's answer: its raster keys, or 409 because these results have none. */
	view?: { distance: string | null; none: string | null } | 'conflict';
	/** A run holds the project's database: every read of it is refused. */
	locked?: () => boolean;
	resultSet?: () => string;
	reasons?: string[];
	results?: string;
	/** The run is the project's first: it replaces no results. */
	first?: boolean;
	/** Whole-city figures besides the standard two. */
	figures?: Record<string, number>;
	heatWindow?: [string, string];
	/** The raster of the temperature layer; empty when these results wrote none. */
	temperature?: string;
};

/** A project with published whole-city results. */
function wirePublished(overall: string, options: Published = {}) {
	const locked = options.locked ?? (() => false);
	const listed = options.listed ?? (() => !locked());
	const resultSet = options.resultSet ?? (() => 'rs-1');
	const view = options.view ?? { distance: 'walk', none: 'none' };
	wireGet(overall);
	const answer = get.getMockImplementation()!;
	const ok = (data: unknown) =>
		Promise.resolve({ data, error: undefined, response: new Response() });
	get.mockImplementation((path: string) => {
		if (
			locked() &&
			['/geojson', '/city-summary', '/view', '/attribution'].some((read) => path.endsWith(read))
		)
			return Promise.resolve({
				data: undefined,
				error: { status: 409, code: 'pipeline_running' },
				response: new Response(null, { status: 409 })
			});
		if (path.endsWith('/analysis/state')) {
			const comp = (status: string, completed_at: string | null = null) => ({
				status,
				run_id: null,
				completed_at,
				reason_codes: []
			});
			// As the server says it: results a run replaces are `running`, with their date.
			const replaced = options.workflow?.() ? 'running' : (options.results ?? 'stale');
			return ok({
				project_id: 'p1',
				map_layers: comp('current'),
				indicators: comp('stale'),
				results: comp(replaced, options.first ? null : '2026-10-11T12:00:00Z'),
				overall_status: options.workflow && !options.workflow() ? 'current' : overall,
				reasons: options.reasons ?? [],
				active_run_id: null
			});
		}
		if (path.endsWith('/workflow-state')) return ok(options.workflow?.() ?? null);
		if (path.endsWith('/layers/{type_slug}/geojson'))
			return ok({
				type: 'FeatureCollection',
				features: [
					{ type: 'Feature', geometry: square(9), properties: { buffered_from: 'x' } },
					{ type: 'Feature', geometry: square(7), properties: {} }
				]
			});
		if (path.endsWith('/layers'))
			return ok({
				project_id: 'p1',
				version: 'h1',
				has_data: true,
				pipeline_running: false,
				compute_running: false,
				data_state: 'current',
				layers: [
					{ type_slug: 'region' },
					{
						id: 'heat_lst',
						type_slug: 'grid_cell',
						raster_url: (options.temperature ?? '/lst.json') || null
					}
				]
			});
		if (path === '/api/v1/projects/{project_id}/indicators') {
			const computed = listed();
			return ok({
				items: [
					{
						slug: TRANSIT,
						result_grain: 'region',
						computed,
						result_set_id: computed ? resultSet() : null
					}
				]
			});
		}
		if (path.endsWith('/workspace'))
			return ok(
				workspaceOf(listed() ? resultSet() : null, {
					local_nh_population_density: `/density-${resultSet()}.json`,
					urban_heat_guhvi_class: `/heat-${resultSet()}.json`
				})
			);
		if (path.endsWith('/city-summary'))
			return ok({
				heat_window: options.heatWindow ?? null,
				computed_at: '2026-10-11T12:00:00Z',
				figures: [
					{ slug: TRANSIT, value: 64.89, reference: { p25: 28.66, p50: 40.09, p75: 48.15 } },
					{ slug: 'region_population', value: 192_013 },
					...Object.entries(options.figures ?? {}).map(([slug, value]) => ({ slug, value }))
				]
			});
		if (path.endsWith('/metrics'))
			return ok({ items: metricsOf([TRANSIT, ...Object.keys(options.figures ?? {})]) });
		if (path.endsWith('/attribution')) return ok({ credits: CREDITS });
		if (path.endsWith('/access/{key}/view'))
			return view === 'conflict'
				? Promise.resolve({
						data: undefined,
						error: { status: 409, code: 'precondition_failed' },
						response: new Response(null, { status: 409 })
					})
				: ok({
						distance_raster_key: view.distance,
						no_result_raster_key: view.none,
						destination: 'public transport stop',
						horizon_m: 1000,
						// Counted at every limit, and past the search in the last class.
						classes: {
							breaks: [250, 500, 1000, 1500, 2000],
							cells: [5, 4, 3, 0, 0, 2],
							population: [50, 40, 30, 0, 0, 20]
						}
					});
		return answer(path);
	});
}

const PHASES = ['data_preparation', 'indicator_computation', 'report_generation'];
/** A run whose `current` phase is executing. */
const runIn = (current: string) => ({
	workflow_run_id: 'w1',
	status: 'running',
	scope: 'required',
	target_phase: 'report_generation',
	phases: PHASES.map((phase_key, index) => ({
		id: `p-${phase_key}`,
		phase_key,
		position: (index + 1) * 100,
		status:
			phase_key === current ? 'running' : index < PHASES.indexOf(current) ? 'succeeded' : 'blocked',
		steps_total: 0,
		steps_done: 0,
		warning_count: 0,
		freshness: 'stale'
	}))
});

/** Answers `/metrics` with `reply`, and everything else as wired before. */
function wireMetrics(reply: () => Promise<unknown>) {
	const answer = get.getMockImplementation()!;
	get.mockImplementation((path: string) => (path.endsWith('/metrics') ? reply() : answer(path)));
}
const TRANSIT_HIDDEN = { data: { items: metricsOf([TRANSIT], 'hidden') }, error: undefined };

/** Every text the page has shown, however briefly. */
function watchText() {
	const seen: string[] = [];
	const observer = new MutationObserver(() => seen.push(document.body.textContent ?? ''));
	observer.observe(document.body, { childList: true, subtree: true, characterData: true });
	return { seen, stop: () => observer.disconnect() };
}

/** The access views asked for, each once. */
const views = () =>
	get.mock.calls
		.filter(([path]) => String(path).endsWith('/access/{key}/view'))
		.map((call) => call[1].params);
const viewKeys = () => views().map(({ path }) => path.key);
const viewQueries = () => views().map(({ query }) => query);
/** What the map's legend counts from. */
const counted = () =>
	JSON.parse(document.querySelector('[data-testid="profile-map"]')!.getAttribute('data-counted')!);

const asked = (suffix: string) =>
	get.mock.calls.filter((call) => String(call[0]).endsWith(suffix)).length;

/** The page's standing rules, whatever it shows. */
function expectOneWayForward() {
	expect(document.querySelectorAll('[data-role="next-action"]')).toHaveLength(1);
	expect(document.querySelectorAll('[role="progressbar"]')).toHaveLength(0);
}

test('results up to date: the city profile over its one map', async () => {
	wirePublished('current', { results: 'current' });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect
		.element(screen.getByRole('heading', { level: 1, name: 'Test City' }))
		.toBeInTheDocument();
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	const map = screen.getByTestId('profile-map');
	await expect
		.element(map)
		.toHaveAttribute('data-value-raster', '/api/v1/projects/p1/rasters/walk.json');
	await expect
		.element(map)
		.toHaveAttribute('data-no-result-raster', '/api/v1/projects/p1/rasters/none.json');
	await expect.element(map).toHaveAttribute('data-title', 'Walking distance (km)');
	// The area the results were computed over, not its buffer or the draft's.
	await expect.element(map).toHaveAttribute('data-region', JSON.stringify(square(7)));
	await expect.element(map).toHaveAttribute('data-credits', String(CREDITS.length));

	expect(cta()?.textContent?.trim()).toBe('Explore results');
	expect(cta()?.getAttribute('href')).toBe('/projects/p1/analysis?metric=sp_access_pt_any_score');
	expect(screen.getByTestId('project-state').query()).toBeNull();
	expectOneWayForward();
	// The profile replaced the city summary and the project card.
	expect(screen.getByText('City summary').query()).toBeNull();
	expect(screen.getByRole('link', { name: 'Edit region' }).query()).toBeNull();
	// Counted in the one request, and added up to the classes a 1 km search leaves.
	expect(viewKeys()).toEqual(['pt_any']);
	expect(viewQueries()).toEqual([
		{ statistic: 'median_distance', breaks: [250, 500, 1000, 1500, 2000] }
	]);
	expect(counted()).toMatchObject({
		legend: 'Walk to the nearest public transport stop',
		tally: { breaks: [250, 500, 1000], cells: [5, 4, 3, 2], population: [50, 40, 30, 20] },
		resultSetId: null
	});
});

test('an address looked up answers in its card and puts its pin on the map, until it is cleared', async () => {
	// A second walk, the first of the list: the map opens on it, not on the stop.
	wirePublished('current', {
		results: 'current',
		figures: { pop_pct_access_500m_fresh_food_market_score: 56 }
	});
	const preview = post.getMockImplementation()!;
	const lookups = () =>
		post.mock.calls.filter(([path]) => String(path).endsWith('/address-lookup')).length;
	post.mockImplementation((path: string) =>
		path.endsWith('/address-lookup')
			? Promise.resolve({ data: FOUND, error: undefined, response: new Response() })
			: preview(path)
	);
	const client = new QueryClient();
	const screen = await render(Harness, { client });
	const field = screen.getByRole('textbox', { name: 'Search an address' });
	await field.fill('Triana 50');
	expect(lookups()).toBe(0);
	await screen.getByRole('button', { name: 'Look up address' }).click();

	await expect
		.element(screen.getByTestId('address-answer'))
		.toMatchTextContent(/Calle Mayor de Triana 50/);
	await expect.element(screen.getByText('2 min', { exact: true })).toBeVisible();
	expect(lookups()).toBe(1);
	// A row of the card is a choice of the map's measure, as the city's figures are.
	const stop = screen
		.getByTestId('address-answer')
		.getByRole('button', { name: /^Public transport stop/ });
	await expect.element(stop).toHaveAttribute('aria-pressed', 'false');
	expect(viewKeys()).toEqual(['fresh_food_market']);
	await stop.click();
	await expect.element(stop).toHaveAttribute('aria-pressed', 'true');
	// The map reads the walk chosen.
	await expect.poll(viewKeys).toContain('pt_any');
	const map = screen.getByTestId('profile-map');
	await expect.element(map).toHaveAttribute('data-pin', '7.02,45.05');
	expectOneWayForward();
	// In no cache, typed or found.
	const cached = [
		...client
			.getQueryCache()
			.getAll()
			.map((query) => [query.queryKey, query.state.data]),
		...client
			.getMutationCache()
			.getAll()
			.map((mutation) => mutation.state)
	];
	expect(JSON.stringify(cached)).not.toContain('Triana');

	await screen.getByRole('button', { name: 'Clear address' }).click();
	await expect.element(map).not.toHaveAttribute('data-pin');
	expect(screen.getByText('2 min', { exact: true }).query()).toBeNull();
});

test('results out of date: a banner says why, over the profile', async () => {
	// What follows from the change is not a second reason.
	wirePublished('stale', { reasons: ['region_changed', 'upstream_output_changed'] });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect
		.element(screen.getByRole('heading', { name: 'Out of date: the study area changed' }))
		.toBeInTheDocument();
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	// Update is the top bar's: the page's one action reads the results.
	expect(screen.getByRole('link', { name: /^update analysis$/i }).query()).toBeNull();
	expect(cta()?.getAttribute('href')).toMatch(/^\/projects\/p1\/analysis(\?metric=|$)/);
	await expect
		.element(screen.getByRole('link', { name: 'Explore results' }).first())
		.toBeInTheDocument();
	expectOneWayForward();
});

test('results missing from the last run: said above the map, but never as a second line', async () => {
	const failedStep = { key: 'loader:heat_season', kind: 'loader', status: 'failed' };
	const run = { phases: [{ status: 'succeeded', warningCount: 1, tasks: [failedStep] }] };
	currentRun.current = run as unknown as typeof currentRun.current;
	try {
		wirePublished('current');
		const upToDate = await render(Harness, { client: new QueryClient() });
		await expect.element(upToDate.getByText(/results are missing for this city/)).toBeVisible();
		await upToDate.unmount();

		wirePublished('stale', { reasons: ['region_changed'] });
		const screen = await render(Harness, { client: new QueryClient() });
		await expect.element(screen.getByTestId('project-state')).toBeVisible();
		expect(screen.getByText(/results are missing for this city/).query()).toBeNull();
	} finally {
		currentRun.current = null;
	}
});

test('no access view for these results: the profile stands, and its address search', async () => {
	wirePublished('current', { results: 'current', view: 'conflict' });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	// The map is told there is no raster, and says so itself.
	await expect.element(screen.getByTestId('profile-map')).not.toHaveAttribute('data-value-raster');
	await expect.element(screen.getByTestId('profile-map')).toHaveAttribute('data-state', 'ready');
	await expect.element(screen.getByRole('textbox', { name: 'Search an address' })).toBeVisible();
	expect(screen.getByRole('alert').query()).toBeNull();
});

test('a hidden metric has no row, and keeps the rest', async () => {
	wirePublished('current', { results: 'current' });
	wireMetrics(() => Promise.resolve(TRANSIT_HIDDEN));
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText(/192,000 residents/)).toBeInTheDocument();
	expect(screen.getByText('65%').query()).toBeNull();
});

test('no figure shows before the project says which ones it shows', async () => {
	wirePublished('current', { results: 'current' });
	let release!: (answer: unknown) => void;
	wireMetrics(() => new Promise((resolve) => (release = resolve)));
	const page = watchText();
	const client = new QueryClient();
	const screen = await render(Harness, { client });

	await expect.poll(() => client.getQueryData(['city-summary', 'p1', 'rs-1'])).toBeTruthy();
	await expect
		.poll(() => document.querySelectorAll('[data-slot="skeleton"]').length)
		.toBeGreaterThan(0);
	release(TRANSIT_HIDDEN);
	await expect.element(screen.getByText(/192,000 residents/)).toBeInTheDocument();
	page.stop();
	expect(page.seen.some((text) => text.includes('65%'))).toBe(false);
});

test('display choices that cannot be read: the project card, with no figure', async () => {
	wirePublished('current', { results: 'current' });
	wireMetrics(() => Promise.resolve({ data: undefined, error: { status: 500 } }));
	const page = watchText();
	const screen = await render(Harness, {
		client: new QueryClient({ defaultOptions: { queries: { retry: false } } })
	});

	await expect.element(screen.getByRole('link', { name: 'Edit region' })).toBeInTheDocument();
	page.stop();
	expect(page.seen.some((text) => text.includes('65%') || text.includes('192,000'))).toBe(false);
	expectOneWayForward();
});

test('incomplete: the project card, not the profile', async () => {
	wirePublished('incomplete');
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByTestId('project-state')).toBeInTheDocument();
	await expect.element(screen.getByRole('link', { name: 'Edit region' })).toBeInTheDocument();
	expect(screen.getByTestId('profile-map').query()).toBeNull();
	// The way forward is Update, in the top bar.
	expect(cta()).toBeNull();
});

test('a cancelled run is called cancelled, as in the top bar, with no command of its own', async () => {
	wirePublished('failed');
	const answer = get.getMockImplementation()!;
	get.mockImplementation((path: string, ...rest: unknown[]) =>
		path.endsWith('/workflow-state')
			? Promise.resolve({
					data: { workflow_run_id: 'w1', status: 'cancelled', phases: [] },
					error: undefined,
					response: new Response()
				})
			: answer(path, ...rest)
	);
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Run cancelled')).toBeInTheDocument();
	expect(screen.getByText("Last run didn't finish").query()).toBeNull();
	expect(screen.getByRole('link', { name: 'Update analysis' }).query()).toBeNull();
});

test('failed over earlier results: the profile stays, under what happened', async () => {
	wirePublished('failed');
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByTestId('profile-map')).toBeInTheDocument();
	await expect.element(screen.getByText("Last run didn't finish")).toBeInTheDocument();
	await screen.getByRole('button', { name: 'See what happened' }).click();
	expect(currentRun.panelOpen).toBe(true);
	expectOneWayForward();
});

test('failed with nothing to show: the project card', async () => {
	wirePublished('failed', { listed: () => false, results: 'missing' });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByTestId('project-state')).toBeInTheDocument();
	expect(screen.getByTestId('profile-map').query()).toBeNull();
	expectOneWayForward();
});

test('before a first analysis there is no empty profile', async () => {
	wirePublished('stale', { listed: () => false, results: 'missing' });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByRole('link', { name: 'Edit region' })).toBeInTheDocument();
	expect(screen.getByTestId('profile-map').query()).toBeNull();
	expect(document.querySelectorAll('[data-slot="skeleton"]')).toHaveLength(0);
});

test('a re-run withholds the results during data preparation, then shows the previous ones', async () => {
	// Where the server reads beside the indicator run (Postgres): once data preparation
	// hands over, the page fetches the listing again and the previous results return for
	// the rest of the run, with their date.
	let phase: 'preparing' | 'computing' = 'preparing';
	wirePublished('running', {
		listed: () => phase === 'computing',
		workflow: () => runIn(phase === 'preparing' ? 'data_preparation' : 'indicator_computation')
	});
	const client = new QueryClient();
	const screen = await render(Harness, { client });

	await expect
		.element(
			screen.getByText(
				"The city's results come back here when they can be read again, at the latest when this run ends."
			)
		)
		.toBeInTheDocument();
	expect(document.querySelectorAll('[data-slot="skeleton"]').length).toBeGreaterThan(0);
	expectOneWayForward();
	// The database is held: nothing asks for what it cannot answer.
	expect(asked('/city-summary') + asked('/view') + asked('/geojson')).toBe(0);
	const before = asked('/indicators');

	phase = 'computing';
	await client.invalidateQueries({ queryKey: ['project-workflow-state', 'p1'] });

	await expect.poll(() => asked('/indicators')).toBeGreaterThan(before);
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	await expect
		.element(
			screen.getByText('The figures below are from the previous analysis until this run ends.')
		)
		.toBeInTheDocument();
	await expect.poll(() => document.querySelectorAll('[data-slot="skeleton"]').length).toBe(0);
	expectOneWayForward();
});

// A run that keeps the project's database to itself while it prepares the data and
// computes the indicators (DuckDB): every read is refused and the listing reports
// nothing computed.
const strictClient = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });
/** The next poll. Never in the same millisecond as the last answer, as here it could be:
 *  the page tells an old listing from a new one by its time. */
const refresh = async (client: QueryClient, ...keys: string[]) => {
	await new Promise((resolve) => setTimeout(resolve, 10));
	await Promise.all(keys.map((key) => client.invalidateQueries({ queryKey: [key, 'p1'] })));
};

test('a run over a profile on screen keeps it to the end, then shows the new results', async () => {
	let phase: string | null = null;
	let resultSet = 'rs-1';
	wirePublished('running', {
		locked: () => phase !== null,
		workflow: () => phase && runIn(phase),
		resultSet: () => resultSet
	});
	const client = strictClient();
	const screen = await render(Harness, { client });
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	const map = screen.getByTestId('profile-map');
	await expect
		.element(map)
		.toHaveAttribute('data-value-raster', '/api/v1/projects/p1/rasters/walk.json');

	const page = watchText();
	phase = 'data_preparation';
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await expect.element(screen.getByText(/figures below are from the previous/)).toBeInTheDocument();

	const views = asked('/view');
	phase = 'indicator_computation';
	await refresh(client, 'project-workflow-state');
	await expect.poll(() => asked('/view')).toBeGreaterThan(views);
	await expect
		.poll(() =>
			client.getQueryData<{ items: { computed: boolean }[] }>(['project-indicators', 'p1'])
		)
		.toMatchObject({ items: [{ computed: false }] });
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	await expect.element(screen.getByText(/figures below are from the previous/)).toBeInTheDocument();
	await expect
		.element(map)
		.toHaveAttribute('data-value-raster', '/api/v1/projects/p1/rasters/walk.json');
	expectOneWayForward();

	phase = null;
	resultSet = 'rs-2';
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await expect.poll(() => client.getQueryData(['city-summary', 'p1', 'rs-2'])).toBeTruthy();
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	await expect.element(screen.getByTestId('profile-map')).toBeInTheDocument();
	page.stop();
	// The project card never stood in for it.
	expect(page.seen.some((text) => text.includes('Edit region'))).toBe(false);
	expectOneWayForward();
});

test('while the reports are written, the new figures are not called the previous ones', async () => {
	let phase = 'indicator_computation';
	wirePublished('running', {
		workflow: () => runIn(phase),
		resultSet: () => (phase === 'report_generation' ? 'rs-2' : 'rs-1')
	});
	const client = strictClient();
	const screen = await render(Harness, { client });
	await expect.element(screen.getByText(/figures below are from the previous/)).toBeInTheDocument();

	phase = 'report_generation';
	await refresh(client, 'project-workflow-state');
	await expect.poll(() => client.getQueryData(['city-summary', 'p1', 'rs-2'])).toBeTruthy();
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	expect(screen.getByText(/figures below are from the previous/).query()).toBeNull();
	expect(screen.getByTestId('project-state').query()).toBeNull();
	expectOneWayForward();
});

test('a map first asked for during a run says why it is missing, and comes back after it', async () => {
	let phase: string | null = 'indicator_computation';
	wirePublished('running', {
		locked: () => phase !== null,
		listed: () => true,
		workflow: () => phase && runIn(phase)
	});
	const client = strictClient();
	client.setQueryData(['city-summary', 'p1', 'rs-1'], {
		computed_at: '2026-10-11T12:00:00Z',
		figures: [{ slug: TRANSIT, value: 64.89 }]
	});
	const screen = await render(Harness, { client });

	await expect.element(screen.getByText(/cannot be read while the run/)).toBeVisible();
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();

	phase = null;
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await expect
		.element(screen.getByTestId('profile-map'))
		.toHaveAttribute('data-value-raster', '/api/v1/projects/p1/rasters/walk.json');
});

test('a page opened during such a run holds the place of the results until it ends', async () => {
	let phase: string | null = 'data_preparation';
	wirePublished('running', {
		locked: () => phase !== null,
		workflow: () => phase && runIn(phase)
	});
	const client = strictClient();
	const screen = await render(Harness, { client });
	await expect.element(screen.getByText(/results come back here/)).toBeInTheDocument();

	const page = watchText();
	const listings = asked('/indicators');
	phase = 'indicator_computation';
	await refresh(client, 'project-workflow-state');
	await expect.poll(() => asked('/indicators')).toBeGreaterThan(listings);
	await expect.element(screen.getByText(/results come back here/)).toBeInTheDocument();
	expectOneWayForward();

	phase = null;
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	page.stop();
	expect(page.seen.some((text) => text.includes('Edit region'))).toBe(false);
});

test('a first run is told on the project card: it has no results to bring back', async () => {
	wirePublished('running', {
		locked: () => true,
		first: true,
		workflow: () => runIn('indicator_computation')
	});
	const page = watchText();
	const screen = await render(Harness, { client: strictClient() });

	await expect.element(screen.getByRole('link', { name: 'Edit region' })).toBeInTheDocument();
	page.stop();
	expect(page.seen.some((text) => text.includes('results come back here'))).toBe(false);
	expect(document.querySelectorAll('[data-slot="skeleton"]')).toHaveLength(0);
	expect(screen.getByTestId('project-state').query()).toBeNull();
	expect(cta()).toBeNull();
});

test('a map is asked for again on each visit, and stands through a run that refuses it', async () => {
	let phase: string | null = null;
	wirePublished('running', { locked: () => phase !== null, workflow: () => phase && runIn(phase) });
	const client = strictClient();
	const drawn = ['data-value-raster', '/api/v1/projects/p1/rasters/walk.json'] as const;
	let screen = await render(Harness, { client });
	await expect.element(screen.getByTestId('profile-map')).toHaveAttribute(...drawn);
	await screen.unmount();

	// The server may have dropped the raster since: nothing is drawn before it answers.
	const views = asked('/view');
	const answer = get.getMockImplementation()!;
	let release!: () => void;
	const held = new Promise<void>((resolve) => (release = resolve));
	get.mockImplementation(async (path: string) => {
		if (path.endsWith('/view')) await held;
		return answer(path);
	});
	screen = await render(Harness, { client });
	await expect.poll(() => asked('/view')).toBeGreaterThan(views);
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	await expect.element(screen.getByTestId('profile-map')).toHaveAttribute('data-state', 'pending');
	release();
	await expect.element(screen.getByTestId('profile-map')).toHaveAttribute('data-state', 'ready');
	await expect.element(screen.getByTestId('profile-map')).toHaveAttribute(...drawn);
	await screen.unmount();

	phase = 'indicator_computation';
	const refused = asked('/view');
	screen = await render(Harness, { client });
	await expect.poll(() => asked('/view')).toBeGreaterThan(refused);
	await expect.element(screen.getByTestId('profile-map')).toHaveAttribute(...drawn);
});

test('the notes carry no sources while a run refuses them, and read them when it ends', async () => {
	let phase: string | null = null;
	wirePublished('running', { locked: () => phase !== null, workflow: () => phase && runIn(phase) });
	const client = strictClient();
	const screen = await render(Harness, { client });
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
	phase = 'indicator_computation';
	client.removeQueries({ queryKey: ['project-attribution'] });
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await openNotes(screen);
	await expect.element(screen.getByText(/Analysis run of Oct 11, 2026/)).toBeVisible();
	phase = null;
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await expect.element(screen.getByRole('heading', { name: 'Sources' })).toBeInTheDocument();
});

test('a summary refused by a run is read again when the run lets go', async () => {
	let phase: string | null = 'indicator_computation';
	wirePublished('running', {
		locked: () => phase !== null,
		listed: () => true,
		workflow: () => phase && runIn(phase)
	});
	const client = strictClient();
	const screen = await render(Harness, { client });
	await expect.poll(() => asked('/city-summary')).toBeGreaterThan(0);
	await expect.element(screen.getByText(/results come back here/)).toBeInTheDocument();

	phase = null;
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await expect.element(screen.getByText('65%').first()).toBeInTheDocument();
});

// --- the topics --------------------------------------------------------------------

const DENSITY = 'pop_pct_nh_population_density_meets_threshold';
const SURFACE = 'pop_urban_heat_land_surface_temp_c';
const mapSources = () =>
	[...document.querySelectorAll('[data-testid="profile-map"]')].map((map) =>
		map.getAttribute('data-value-raster')
	);

test('each measure chosen draws its own raster, on the one map', async () => {
	wirePublished('current', {
		results: 'current',
		figures: { [DENSITY]: 88, [SURFACE]: 31.2 },
		heatWindow: ['2026-05-01', '2026-08-31']
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('profile-map');
	await expect.element(map).toHaveAttribute('data-title', 'Walking distance (km)');
	const element = map.element();

	await screen.getByRole('button', { name: 'Walkability' }).click();
	await expect.poll(mapSources).toEqual(['/density-rs-1.json']);
	expect(counted()).toEqual({
		legend: null,
		tally: null,
		resultSetId: 'local_nh_population_density-rs-1'
	});
	await screen.getByRole('button', { name: 'Heat', exact: true }).click();
	await expect.poll(mapSources).toEqual(['/lst.json']);
	// An input layer has no counts to ask for.
	expect(counted()).toEqual({ legend: null, tally: null, resultSetId: null });
	expect(map.element()).toBe(element);
	expect(document.querySelectorAll('h1')).toHaveLength(1);
	expectOneWayForward();
});

test('phone: the map takes the screen, and a bar names its figure and opens the others', async () => {
	await screenPage.viewport(375, 812);
	onTestFinished(() => screenPage.viewport(1280, 800));
	wirePublished('current', { results: 'current', figures: { [DENSITY]: 88 } });
	const screen = await render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByTestId('profile-map'))
		.toHaveAttribute('data-title', 'Walking distance (km)');
	// The figures wait behind the bar; the page keeps its name.
	expect(screen.getByTestId('statement').query()).toBeNull();
	expect(document.querySelectorAll('h1')).toHaveLength(1);

	await screen.getByRole('button', { name: /65%/ }).click();
	const sheet = screen.getByRole('dialog', { name: 'Test City' });
	// Another topic keeps the sheet open, over the map of its first figure.
	await sheet.getByRole('button', { name: 'Walkability' }).click();
	await expect.poll(mapSources).toEqual(['/density-rs-1.json']);
	await expect.element(sheet).toBeVisible();
	// A figure chosen closes it.
	await sheet.getByRole('button', { name: /88%/ }).click();
	await expect.poll(() => screen.getByRole('dialog').query()).toBeNull();
	await expect.element(screen.getByRole('button', { name: /88%/ })).toBeVisible();
});

test('phone: the bar takes the whole row until there is a map to search on', async () => {
	await screenPage.viewport(375, 812);
	onTestFinished(() => screenPage.viewport(1280, 800));
	wirePublished('current', { results: 'current' });
	const answer = get.getMockImplementation()!;
	let release!: () => void;
	const held = new Promise<void>((resolve) => (release = resolve));
	get.mockImplementation(async (path: string) => {
		if (path.endsWith('/city-summary')) await held;
		return answer(path);
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const opener = screen.getByRole('button', { name: 'Search', exact: true });
	const bar = (name: string | RegExp) =>
		screen.getByRole('button', { name }).element().parentElement!.parentElement!.parentElement!;
	const gap = (name: string | RegExp) => getComputedStyle(bar(name)).right;
	await expect.element(screen.getByRole('button', { name: 'Test City' })).toBeVisible();
	expect(opener.query()).toBeNull();
	expect(gap('Test City')).toBe('12px');
	release();
	await expect.element(opener).toBeVisible();
	// The square of the search, and 8 px.
	expect(gap(/65%/)).toBe('66px');
});

test('an answer gives the map the room the card leaves', async () => {
	wirePublished('current', { results: 'current' });
	const preview = post.getMockImplementation()!;
	post.mockImplementation((path: string) =>
		path.endsWith('/address-lookup')
			? Promise.resolve({ data: FOUND, error: undefined, response: new Response() })
			: preview(path)
	);
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('profile-map');
	await expect.element(map).toBeInTheDocument();
	const read = (name: string) => JSON.parse(map.element().getAttribute(name)!);
	const box = (of: Element) => of.getBoundingClientRect();
	const field = screen.getByRole('textbox', { name: 'Search an address' });
	expect(read('data-padding').left).toBe(64);
	await field.fill('Triana 50');
	await userEvent.keyboard('{Enter}');
	await expect.poll(() => read('data-padding').left).toBeGreaterThanOrEqual(320);
	// The card, and 16 px.
	const card = document.querySelector('form[role="search"]')!.parentElement!;
	expect(read('data-padding').left).toBeCloseTo(
		box(card).right - box(card.offsetParent!).left + 16,
		0
	);
	expect(read('data-answered')).toBe(true);
	await screen.getByRole('button', { name: 'Clear address' }).click();
	await expect.poll(() => read('data-padding').left).toBe(64);

	await screenPage.viewport(375, 812);
	onTestFinished(() => screenPage.viewport(1280, 800));
	const opener = screen.getByRole('button', { name: 'Search', exact: true });
	await expect.element(opener).toBeVisible();
	expect(read('data-padding').bottom).toBe(24);
	// Beside the bar of the figures, not over it.
	const bar = screen.getByRole('button', { name: /65%/ });
	expect(box(bar.element()).right).toBeLessThan(box(opener.element()).left);
	// Under the field, then under the address, the bar is out of reach.
	const covered = () => bar.element().closest('[inert]') !== null;
	expect(covered()).toBe(false);
	await opener.click();
	await expect.element(field).toHaveFocus();
	expect(covered()).toBe(true);
	await field.fill('Triana 50');
	await userEvent.keyboard('{Enter}');
	const sheet = screen.getByRole('region', { name: FOUND.label! });
	await expect.element(sheet).toBeVisible();
	expect(covered()).toBe(true);
	// The map has the pin only with the room the sheet takes: it goes there once.
	const rooms: number[] = [];
	const seen = new MutationObserver(() => {
		if (map.element().hasAttribute('data-pin')) rooms.push(read('data-padding').bottom);
	});
	seen.observe(map.element(), { attributes: true });
	onTestFinished(() => seen.disconnect());
	if (map.element().hasAttribute('data-pin')) rooms.push(read('data-padding').bottom);
	await expect.element(map).toHaveAttribute('data-pin', '7.02,45.05');
	await expect.poll(() => read('data-padding').bottom).toBe(sheet.element().clientHeight);
	expect(rooms.every((bottom) => bottom > 24)).toBe(true);
	// The map keeps its buttons until the whole list is open.
	expect(read('data-bare')).toBe(false);
	expect(read('data-padding').bottom).toBeGreaterThan(24);
	expect(read('data-answered')).toBe(true);
	await screen.getByRole('button', { name: 'Clear address' }).click();
	await expect.poll(() => read('data-answered')).toBe(false);
	await expect.poll(() => read('data-padding').bottom).toBe(24);
	await expect.element(bar).toBeVisible();
	expect(covered()).toBe(false);
});

test('between a tablet and a desk, the city card is its bar beside an answer', async () => {
	await screenPage.viewport(900, 800);
	onTestFinished(() => screenPage.viewport(1280, 800));
	wirePublished('current', { results: 'current' });
	const preview = post.getMockImplementation()!;
	post.mockImplementation((path: string) =>
		path.endsWith('/address-lookup')
			? Promise.resolve({ data: FOUND, error: undefined, response: new Response() })
			: preview(path)
	);
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('profile-map');
	await expect.element(map).toBeInTheDocument();
	const read = (name: string) => JSON.parse(map.element().getAttribute(name)!);
	const card = () => document.querySelector('#city-profile-title');
	expect(read('data-padding').right).toBe(376);
	expect(card()).not.toBeNull();
	await screen.getByRole('textbox', { name: 'Search an address' }).fill('Triana 50');
	await userEvent.keyboard('{Enter}');
	// The map has the card's room; the page keeps its name.
	await expect.poll(() => read('data-padding').right).toBe(64);
	expect(card()).toBeNull();
	await expect.element(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Test City');
	// The bar gives the card back, for as long as the answer stands.
	await screen.getByRole('button', { name: /65%/ }).click();
	await expect.poll(() => read('data-padding').right).toBe(376);
	expect(card()).not.toBeNull();
	await screen.getByRole('button', { name: 'Clear address' }).click();
	await screen.getByRole('textbox', { name: 'Search an address' }).fill('Triana 50');
	await userEvent.keyboard('{Enter}');
	await expect.poll(() => read('data-padding').right).toBe(64);
});

/** The page's notes are behind the information button. */
async function openNotes(screen: Awaited<ReturnType<typeof render>>) {
	await screen.getByRole('button', { name: 'More information' }).click();
	await screen.getByRole('button', { name: 'About these figures' }).click();
}

test('Escape closes the notes, then the hint they opened from', async () => {
	wirePublished('current', { results: 'current' });
	const screen = await render(Harness, { client: new QueryClient() });
	await openNotes(screen);
	const notes = screen.getByRole('dialog', { name: 'About these figures' });
	await expect.element(notes).toBeVisible();
	await userEvent.keyboard('{Escape}');
	await expect.element(notes).not.toBeInTheDocument();
	const about = screen.getByRole('button', { name: 'About these figures' });
	await expect.element(about).toHaveFocus();
	await userEvent.keyboard('{Escape}');
	await expect.element(about).not.toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: 'More information' })).toHaveFocus();
});

test('results from before the daily needs figure: the rest shows, and the temperature has no map', async () => {
	wirePublished('stale', { figures: { [SURFACE]: 39.9 }, temperature: '' });
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByRole('button', { name: 'Access', exact: true })).toBeVisible();
	expect(screen.getByRole('button', { name: 'Walkability' }).query()).toBeNull();
	await screen.getByRole('button', { name: 'Heat', exact: true }).click();
	await expect.element(screen.getByTestId('statement')).toMatchTextContent(/39\.9/);
	// The map says that it is not available (`ProfileMap`).
	expect(mapSources()).toEqual([null]);
	expect(document.body.textContent).not.toContain('Not measured');
});

test('the notes: how it is measured, the run and the credits', async () => {
	wirePublished('current', { results: 'current', figures: { [DENSITY]: 88 } });
	const screen = await render(Harness, { client: new QueryClient() });
	await openNotes(screen);
	const notes = screen.getByRole('dialog', { name: 'About these figures' });
	await expect.element(notes.getByText(/Density: 5,700\+/)).toBeVisible();
	await expect
		.element(
			notes.getByText(
				"Walking maps show the middle walking distance of each square's street points; a point that reaches nothing counts as the farthest. Uncoloured squares have no street points to measure from."
			)
		)
		.toBeVisible();
	await expect
		.element(
			notes.getByText(
				/Analysis run of Oct 11, 2026\. This page and the full spatial report use the same analysis run\./
			)
		)
		.toBeVisible();
	await expect
		.element(notes.getByRole('link', { name: 'Study area and data dates' }))
		.toHaveAttribute('href', '/projects/p1/data');
	await expect.element(notes.getByRole('heading', { name: 'Sources' })).toBeVisible();
	const names = [...notes.element().querySelectorAll('li')];
	const sources = names.slice(names.findIndex((li) => li.textContent?.includes('Population <b>')));
	expect(sources.map((li) => li.textContent)).toEqual([
		'Population <b>grid</b> (CC-BY-4.0)',
		'Satellite inputs (Several terms)',
		'Bus feed (CC-BY-4.0)',
		'Tram feed (CC-BY-4.0)',
		'© Population makers',
		'Landsat 8, MODIS and WorldPop, by their makers. Contains Copernicus data.',
		'© Operator',
		'© Operator'
	]);
	expect([...sources[0].querySelectorAll('a')].map((a) => a.href)).toEqual([
		'https://example.org/data',
		'https://creativecommons.org/licenses/by/4.0/'
	]);
});

test('through a run the measure on screen keeps the map of its figures', async () => {
	let phase: string | null = null;
	let resultSet = 'rs-1';
	wirePublished('running', {
		locked: () => phase !== null,
		workflow: () => phase && runIn(phase),
		resultSet: () => resultSet,
		figures: { [DENSITY]: 88 }
	});
	const client = strictClient();
	const screen = await render(Harness, { client });
	await screen.getByRole('button', { name: 'Walkability' }).click();
	await expect.poll(mapSources).toEqual(['/density-rs-1.json']);

	// The database is held, and the workspace lists no results.
	phase = 'indicator_computation';
	await refresh(client, 'project-workflow-state', 'analysis-state', 'project-workspace');
	await expect
		.poll(() => client.getQueryData(['project-workspace', 'p1']))
		.toMatchObject({ map_indicators: { items: [] } });
	expect(mapSources()).toEqual(['/density-rs-1.json']);

	const map = document.querySelector('[data-testid="profile-map"]');
	phase = null;
	resultSet = 'rs-2';
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await expect.poll(mapSources).toEqual(['/density-rs-2.json']);
	// The same map all along, on the measure the reader chose.
	expect(document.querySelector('[data-testid="profile-map"]')).toBe(map);
});
