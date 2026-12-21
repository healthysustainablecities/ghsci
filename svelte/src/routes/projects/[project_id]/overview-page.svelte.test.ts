import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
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

import Harness from './ProjectOverviewTestHarness.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';
import { FOUND } from '#lib/test/addressLookup.js';

/** The workspace of the generation `resultSet` names: its city results and its maps. */
const workspaceOf = (resultSet: string | null, rasters: Record<string, string> = {}) => ({
	city_indicators: { items: resultSet ? [{ slug: 'city', result_set_id: resultSet }] : [] },
	map_indicators: {
		items: Object.entries(resultSet ? rasters : {}).map(([slug, raster_url]) => ({
			slug,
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

// The intent is what makes the CTA a command rather than a signpost, so it belongs
// on exactly the branches whose verb is a run verb — and nowhere else.
const BRANCHES: { status: string; label: RegExp; autorun: boolean }[] = [
	{ status: 'missing', label: /^run analysis$/i, autorun: true },
	{ status: 'stale', label: /^update analysis$/i, autorun: true },
	{ status: 'incomplete', label: /^update analysis$/i, autorun: true },
	// Not a run verb: this one would fire a forced full re-run over results the
	// user came to read.
	{ status: 'current', label: /^explore results$/i, autorun: false },
	// Not a run verb: the restart phase is chosen from state this page never reads,
	// and the user has a retry-or-rebuild decision to make first.
	{ status: 'failed', label: /^inspect the failure$/i, autorun: false },
	{ status: 'running', label: /^follow progress$/i, autorun: false }
];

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

test('results out of date: the state block counts indicators, not their outputs', async () => {
	wireIndicatorCounts('stale');
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText('36 of 38')).toBeInTheDocument();
});

for (const branch of BRANCHES) {
	test(`${branch.status} → names the command the Analysis page names, and ${
		branch.autorun ? 'issues it' : 'only navigates'
	}`, async () => {
		wireGet(branch.status);
		const screen = await render(Harness, { client: new QueryClient() });

		await expect.element(screen.getByRole('link', { name: branch.label })).toBeInTheDocument();

		const href = cta()?.getAttribute('href') ?? '';
		expect(href, 'the CTA must stay scoped to the open project').toMatch(
			/^\/projects\/p1(\/|\?|$)/
		);
		expect(new URL(href, 'http://localhost').searchParams.has('autorun')).toBe(branch.autorun);
	});
}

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
				layers: [{ type_slug: 'region' }]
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
					local_walkability: `/walk-${resultSet()}.json`,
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
						horizon_m: 2000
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
const TRANSIT_HIDDEN = {
	data: { items: [{ key: 'pt', display: 'hidden', grains: [{ grain: 'region', slug: TRANSIT }] }] },
	error: undefined
};

/** Every text the page has shown, however briefly. */
function watchText() {
	const seen: string[] = [];
	const observer = new MutationObserver(() => seen.push(document.body.textContent ?? ''));
	observer.observe(document.body, { childList: true, subtree: true, characterData: true });
	return { seen, stop: () => observer.disconnect() };
}

/** The access views asked for, each once. */
const viewKeys = () =>
	get.mock.calls
		.filter(([path]) => String(path).endsWith('/access/{key}/view'))
		.map((call) => call[1].params.path.key);

const asked = (suffix: string) =>
	get.mock.calls.filter((call) => String(call[0]).endsWith(suffix)).length;

/** The page's standing rules, whatever it shows. */
function expectOneWayForward() {
	expect(document.querySelectorAll('[data-role="next-action"]')).toHaveLength(1);
	expect(document.querySelectorAll('[role="progressbar"]')).toHaveLength(0);
}

test('results up to date: the city profile, its map and its legend', async () => {
	wirePublished('current', { results: 'current' });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect
		.element(screen.getByRole('heading', { level: 1, name: 'Test City' }))
		.toBeInTheDocument();
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
	await expect
		.element(screen.getByText('City profile · results of Oct 11, 2026'))
		.toBeInTheDocument();
	const map = screen.getByTestId('profile-map').first();
	await expect
		.element(map)
		.toHaveAttribute('data-value-raster', '/api/v1/projects/p1/rasters/walk.json');
	await expect
		.element(map)
		.toHaveAttribute('data-no-result-raster', '/api/v1/projects/p1/rasters/none.json');
	await expect.element(map).toHaveAttribute('data-breaks', '400,800,1200,1600,2000');
	// The area the results were computed over, not its buffer or the draft's.
	await expect.element(map).toHaveAttribute('data-region', JSON.stringify(square(7)));
	for (const text of [
		'Longest walk to a daily need',
		'Food market, convenience store, any stop · minutes',
		'<5',
		'5–10',
		'10–15',
		'15–20',
		'20–25',
		'≥25',
		'No result within the 2 km search',
		'Study area'
	])
		await expect.element(screen.getByText(text, { exact: true }).first()).toBeInTheDocument();

	expect(cta()?.textContent?.trim()).toBe('Explore in Analysis');
	expect(cta()?.getAttribute('href')).toBe('/projects/p1/analysis');
	expect(screen.getByTestId('project-state').query()).toBeNull();
	expectOneWayForward();
	// The profile replaced the city summary and the project card.
	expect(screen.getByText('City summary').query()).toBeNull();
	expect(screen.getByRole('link', { name: 'Edit region' }).query()).toBeNull();
	expect(viewKeys()[0]).toBe('daily_needs');
});

test('an address looked up puts its card and pin on the map, until it is closed', async () => {
	wirePublished('current', { results: 'current' });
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
		.element(screen.getByRole('heading', { name: 'Calle Mayor de Triana 50' }))
		.toBeInTheDocument();
	expect(lookups()).toBe(1);
	const map = screen.getByTestId('profile-map').first();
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

	await screen.getByRole('button', { name: 'Close address card' }).click();
	await expect.element(map).not.toHaveAttribute('data-pin');
});

test('results out of date: a banner says why, over the profile and its date', async () => {
	wirePublished('stale', { reasons: ['region_changed'] });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect
		.element(screen.getByRole('heading', { name: 'Results are out of date' }))
		.toBeInTheDocument();
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
	await expect.element(screen.getByText(/results of Oct 11, 2026/)).toBeInTheDocument();
	expect(document.querySelectorAll('[data-testid="project-state"] li')).toHaveLength(1);
	expect(cta()?.textContent?.trim()).toMatch(/^update analysis$/i);
	expect(cta()?.getAttribute('href')).toBe('/projects/p1/analysis?autorun=1');
	await expect
		.element(screen.getByRole('link', { name: 'Explore in Analysis' }).first())
		.toBeInTheDocument();
	expectOneWayForward();
});

test('no access view for these results: the profile stands, without its map', async () => {
	wirePublished('current', { results: 'current', view: 'conflict' });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
	// The map is told there is no raster, and says so itself.
	await expect
		.element(screen.getByTestId('profile-map').first())
		.not.toHaveAttribute('data-value-raster');
	expect(screen.getByRole('textbox', { name: 'Search an address' }).query()).toBeNull();
	expect(screen.getByRole('alert').query()).toBeNull();
});

test('a hidden headline has no row, and keeps the rest', async () => {
	wirePublished('current', { results: 'current' });
	wireMetrics(() => Promise.resolve(TRANSIT_HIDDEN));
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText('192,013')).toBeInTheDocument();
	expect(screen.getByText('64.9%').query()).toBeNull();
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
	await expect.element(screen.getByText('192,013')).toBeInTheDocument();
	page.stop();
	expect(page.seen.some((text) => text.includes('64.9%'))).toBe(false);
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
	expect(page.seen.some((text) => text.includes('64.9%') || text.includes('192,013'))).toBe(false);
	expectOneWayForward();
});

for (const overall of ['failed', 'incomplete']) {
	test(`${overall}: the project card, not the profile`, async () => {
		wirePublished(overall);
		const screen = await render(Harness, { client: new QueryClient() });

		await expect.element(screen.getByTestId('project-state')).toBeInTheDocument();
		await expect.element(screen.getByRole('link', { name: 'Edit region' })).toBeInTheDocument();
		expect(screen.getByRole('heading', { name: 'Share of residents' }).query()).toBeNull();
		expectOneWayForward();
	});
}

test('before a first analysis there is no empty profile', async () => {
	wirePublished('stale', { listed: () => false, results: 'missing' });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByRole('link', { name: 'Edit region' })).toBeInTheDocument();
	expect(screen.getByRole('heading', { name: 'Share of residents' }).query()).toBeNull();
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
	expect(cta()?.textContent?.trim()).toMatch(/^follow progress$/i);
	expectOneWayForward();
	// The database is held: nothing asks for what it cannot answer.
	expect(asked('/city-summary') + asked('/view') + asked('/geojson')).toBe(0);
	const before = asked('/indicators');

	phase = 'computing';
	await client.invalidateQueries({ queryKey: ['project-workflow-state', 'p1'] });

	await expect.poll(() => asked('/indicators')).toBeGreaterThan(before);
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
	await expect
		.element(
			screen.getByText('The figures below are from the previous analysis until this run ends.')
		)
		.toBeInTheDocument();
	// Besides the place of a map the reader has not scrolled to.
	expect(
		document.querySelectorAll('[data-slot="skeleton"]:not([data-testid="profile-topic"] *)')
	).toHaveLength(0);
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
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
	const map = screen.getByTestId('profile-map').first();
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
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
	await expect.element(screen.getByText(/figures below are from the previous/)).toBeInTheDocument();
	await expect
		.element(map)
		.toHaveAttribute('data-value-raster', '/api/v1/projects/p1/rasters/walk.json');
	expectOneWayForward();

	phase = null;
	resultSet = 'rs-2';
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await expect.poll(() => client.getQueryData(['city-summary', 'p1', 'rs-2'])).toBeTruthy();
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
	await expect.element(screen.getByTestId('profile-map').first()).toBeInTheDocument();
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
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
	expect(screen.getByText(/figures below are from the previous/).query()).toBeNull();
	await expect.element(screen.getByText(/continues in the background/)).toBeInTheDocument();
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

	const map = screen.getByTestId('profile-map').first();
	await expect
		.element(map)
		.toHaveAttribute('data-missing', expect.stringMatching(/cannot be read while the run/));
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();

	phase = null;
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await expect
		.element(map)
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
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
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
	await expect.element(screen.getByRole('link', { name: /follow progress/i })).toBeInTheDocument();
	page.stop();
	expect(page.seen.some((text) => text.includes('results come back here'))).toBe(false);
	expect(document.querySelectorAll('[data-slot="skeleton"]')).toHaveLength(0);
	expectOneWayForward();
});

test('a map is asked for again on each visit, and stands through a run that refuses it', async () => {
	let phase: string | null = null;
	wirePublished('running', { locked: () => phase !== null, workflow: () => phase && runIn(phase) });
	const client = strictClient();
	const drawn = ['data-value-raster', '/api/v1/projects/p1/rasters/walk.json'] as const;
	let screen = await render(Harness, { client });
	await expect.element(screen.getByTestId('profile-map').first()).toHaveAttribute(...drawn);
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
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
	expect(mapSources()).toEqual([]);
	release();
	await expect.element(screen.getByTestId('profile-map').first()).toHaveAttribute(...drawn);
	await screen.unmount();

	phase = 'indicator_computation';
	const refused = asked('/view');
	screen = await render(Harness, { client });
	await expect.poll(() => asked('/view')).toBeGreaterThan(refused);
	await expect.element(screen.getByTestId('profile-map').first()).toHaveAttribute(...drawn);
});

test('a topic asks for its map again on each visit', async () => {
	wirePublished('current', { results: 'current' });
	const client = strictClient();
	const asks = () => viewKeys().filter((key) => key === 'pt_any').length;
	const visit = async (times: number) => {
		const screen = await render(Harness, { client });
		await expect.poll(topicTitles).toEqual(['Public transport access']);
		document.querySelector('[data-testid="profile-topic"]')!.scrollIntoView();
		await expect.poll(() => mapSources().length).toBe(2);
		expect(asks()).toBe(times);
		await screen.unmount();
	};
	await visit(1);
	await visit(2);
});

test('the footer shows no sources while a run refuses them, and reads them when it ends', async () => {
	let phase: string | null = 'data_preparation';
	wirePublished('running', { locked: () => phase !== null, workflow: () => phase && runIn(phase) });
	const client = strictClient();
	// The figures are on hand; only the credits are refused.
	const screen = await render(Harness, { client });
	await expect.poll(() => asked('/attribution') + asked('/layers')).toBeGreaterThan(0);
	expect(screen.getByRole('heading', { name: 'Sources' }).query()).toBeNull();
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
	await expect.element(screen.getByText('64.9%').first()).toBeInTheDocument();
});

// --- the topics --------------------------------------------------------------------

const DENSITY = 'pop_pct_nh_population_density_meets_threshold';
const HEAT = 'pop_pct_urban_heat_guhvi_class_5_most_vulnerable';
const FULL = {
	[DENSITY]: 88,
	pop_pct_access_500m_pt_gtfs_freq_20_score: 75,
	pop_pct_access_500m_large_public_green_space_score: 31,
	[HEAT]: 33
};
const topicTitles = () =>
	[...document.querySelectorAll('[data-testid="profile-topic"] h2')].map((h) => h.textContent);
const mapSources = () =>
	[...document.querySelectorAll('[data-testid="profile-map"]')].map((map) =>
		map.getAttribute('data-value-raster')
	);

test('the topics follow the first screen, each with the map of the same results', async () => {
	wirePublished('current', {
		results: 'current',
		figures: FULL,
		heatWindow: ['2026-05-01', '2026-08-31']
	});
	const screen = await render(Harness, { client: new QueryClient() });

	await expect
		.poll(topicTitles)
		.toEqual([
			'Walkability and destination access',
			'Public transport access',
			'Public open space and green cover',
			'Urban heat exposure and vulnerability'
		]);
	for (const topic of document.querySelectorAll('[data-testid="profile-topic"]')) {
		topic.scrollIntoView();
		await expect.poll(() => topic.querySelector('[data-testid="profile-map"]')).toBeTruthy();
	}
	const walk = '/api/v1/projects/p1/rasters/walk.json';
	await expect.poll(mapSources).toEqual([walk, '/walk-rs-1.json', walk, walk, '/heat-rs-1.json']);
	expect(viewKeys().sort()).toEqual(['daily_needs', 'large_public_green_space', 'pt_gtfs_freq_20']);
	expect(document.querySelectorAll('h1')).toHaveLength(1);
	// A panel per topic, and the full credits.
	await expect.poll(() => document.querySelectorAll('details').length).toBe(5);
	expect(document.querySelectorAll('details[open]')).toHaveLength(0);
	const sources = [...document.querySelectorAll('footer li')];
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
	await expect.element(screen.getByText('Analysis run of Oct 11, 2026')).toBeInTheDocument();
	await expect
		.element(
			screen.getByText('Page, city card and full spatial report use the same analysis run', {
				exact: true
			})
		)
		.toBeInTheDocument();
	expectOneWayForward();
});

test('without timetables or heat: any stop, and no heat topic', async () => {
	wirePublished('stale');
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.poll(topicTitles).toEqual(['Public transport access']);
	document.querySelector('[data-testid="profile-topic"]')!.scrollIntoView();
	await expect.poll(viewKeys).toEqual(['daily_needs', 'pt_any']);
	expect(screen.getByText(/heat|GTFS/i).query()).toBeNull();
	expectOneWayForward();
});

test('a hidden metric takes its topic, whose map is never asked for', async () => {
	wirePublished('current', { results: 'current', figures: { [DENSITY]: 88 } });
	wireMetrics(() => Promise.resolve(TRANSIT_HIDDEN));
	await render(Harness, { client: new QueryClient() });

	await expect.poll(topicTitles).toEqual(['Walkability and destination access']);
	expect(viewKeys()).not.toContain('pt_any');
});

test('through a run the topics keep the maps of the figures on screen', async () => {
	let phase: string | null = null;
	let resultSet = 'rs-1';
	wirePublished('running', {
		locked: () => phase !== null,
		workflow: () => phase && runIn(phase),
		resultSet: () => resultSet,
		figures: { [DENSITY]: 88 }
	});
	const client = strictClient();
	await render(Harness, { client });
	await expect.poll(() => document.querySelector('[data-testid="profile-topic"]')).toBeTruthy();
	document.querySelector('[data-testid="profile-topic"]')!.scrollIntoView();
	await expect.poll(mapSources).toContain('/walk-rs-1.json');

	// The database is held, and the workspace lists no results.
	phase = 'indicator_computation';
	await refresh(client, 'project-workflow-state', 'analysis-state', 'project-workspace');
	await expect
		.poll(() => client.getQueryData(['project-workspace', 'p1']))
		.toMatchObject({ map_indicators: { items: [] } });
	expect(mapSources()).toContain('/walk-rs-1.json');

	const topic = document.querySelector('[data-testid="profile-topic"]');
	phase = null;
	resultSet = 'rs-2';
	await refresh(client, 'project-workflow-state', 'analysis-state');
	await expect.poll(mapSources).toContain('/walk-rs-2.json');
	// The same section all along: the page does not jump under its reader.
	expect(document.querySelector('[data-testid="profile-topic"]')).toBe(topic);
	expect(mapSources()).not.toContain('/walk-rs-1.json');
});
