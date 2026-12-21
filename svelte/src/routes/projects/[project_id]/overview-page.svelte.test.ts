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
		// The indicator listing and the metric catalog both read `.items` only.
		return Promise.resolve({ data: { items: [] }, error: undefined });
	});
}

const cta = () => document.querySelector('[data-role="next-action"]') as HTMLAnchorElement | null;

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	post.mockReset();
	// The only POST this page makes is /regions/preview — a read dressed as a POST,
	// because a region can be a whole geometry. The hero formats `area_sqkm` from it.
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

type Published = {
	/** The indicator listing can read the results. */
	listed?: () => boolean;
	workflow?: () => unknown;
	/** The access view's answer: its raster keys, or 409. */
	view?: { distance: string | null; none: string | null } | 'conflict';
	reasons?: string[];
	results?: string;
};

/** A project with published whole-city results. */
function wirePublished(overall: string, options: Published = {}) {
	const listed = options.listed ?? (() => true);
	const view = options.view ?? { distance: 'walk', none: 'none' };
	wireGet(overall);
	const answer = get.getMockImplementation()!;
	const ok = (data: unknown) =>
		Promise.resolve({ data, error: undefined, response: new Response() });
	get.mockImplementation((path: string) => {
		if (path.endsWith('/analysis/state')) {
			const comp = (status: string) => ({ status, run_id: null, reason_codes: [] });
			return ok({
				project_id: 'p1',
				map_layers: comp('current'),
				indicators: comp('stale'),
				results: comp(options.results ?? 'stale'),
				overall_status: overall,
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
						result_set_id: computed ? 'rs-1' : null
					}
				]
			});
		}
		if (path.endsWith('/city-summary'))
			return ok({
				computed_at: '2026-10-11T12:00:00Z',
				figures: [
					{ slug: TRANSIT, value: 64.89, reference: { p25: 28.66, p50: 40.09, p75: 48.15 } },
					{ slug: 'region_population', value: 192_013 }
				]
			});
		if (path.endsWith('/access/{key}/view'))
			return view === 'conflict'
				? Promise.resolve({
						data: undefined,
						error: { status: 409 },
						response: new Response(null, { status: 409 })
					})
				: ok({ distance_raster_key: view.distance, no_result_raster_key: view.none });
		return answer(path);
	});
}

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
	await expect.element(screen.getByText('64.9%')).toBeInTheDocument();
	await expect
		.element(screen.getByText('City profile · results of Oct 11, 2026'))
		.toBeInTheDocument();
	const map = screen.getByTestId('profile-map');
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
		'No route result',
		'Study area'
	])
		await expect.element(screen.getByText(text, { exact: true })).toBeInTheDocument();

	expect(cta()?.textContent?.trim()).toBe('Open in Analysis');
	expect(cta()?.getAttribute('href')).toBe('/projects/p1/analysis');
	expect(screen.getByTestId('project-state').query()).toBeNull();
	expectOneWayForward();
	// The profile replaced the city summary and the project card.
	expect(screen.getByText('City summary').query()).toBeNull();
	expect(screen.getByRole('link', { name: 'Edit region' }).query()).toBeNull();
	// The view is read once, for the daily needs.
	const views = get.mock.calls.filter(([path]) => String(path).endsWith('/access/{key}/view'));
	expect(views).toHaveLength(1);
	expect(views[0][1].params.path).toEqual({ project_id: 'p1', key: 'daily_needs' });
});

test('results out of date: a banner says why, over the profile and its date', async () => {
	wirePublished('stale', { reasons: ['region_changed'] });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect
		.element(screen.getByRole('heading', { name: 'Results are out of date' }))
		.toBeInTheDocument();
	await expect.element(screen.getByText('64.9%')).toBeInTheDocument();
	await expect.element(screen.getByText(/results of Oct 11, 2026/)).toBeInTheDocument();
	expect(document.querySelectorAll('[data-testid="project-state"] li')).toHaveLength(1);
	expect(cta()?.textContent?.trim()).toMatch(/^update analysis$/i);
	expect(cta()?.getAttribute('href')).toBe('/projects/p1/analysis?autorun=1');
	await expect.element(screen.getByRole('link', { name: 'Open in Analysis' })).toBeInTheDocument();
	expectOneWayForward();
});

test('no access view for these results: the profile stands, without its map', async () => {
	wirePublished('current', { results: 'current', view: 'conflict' });
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText('64.9%')).toBeInTheDocument();
	// The map is told there is no raster, and says so itself.
	await expect.element(screen.getByTestId('profile-map')).not.toHaveAttribute('data-value-raster');
	expect(screen.getByRole('alert').query()).toBeNull();
});

test('a hidden headline has no row, and keeps the rest', async () => {
	wirePublished('current', { results: 'current' });
	const answer = get.getMockImplementation()!;
	get.mockImplementation((path: string) =>
		path.endsWith('/metrics')
			? Promise.resolve({
					data: {
						items: [{ key: 'pt', display: 'hidden', grains: [{ grain: 'region', slug: TRANSIT }] }]
					},
					error: undefined
				})
			: answer(path)
	);
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText('192,013')).toBeInTheDocument();
	expect(screen.getByText('64.9%').query()).toBeNull();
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
	// While data preparation rebuilds the project's database the listing reports
	// nothing computed. Once it hands over, the page fetches the listing again and
	// the previous results return for the rest of the run, with their date.
	let phase: 'preparing' | 'computing' = 'preparing';
	const workflowPhase = (phase_key: string, position: number, status: string) => ({
		id: `p-${phase_key}`,
		phase_key,
		position,
		status,
		steps_total: 0,
		steps_done: 0,
		warning_count: 0,
		freshness: 'stale'
	});
	wirePublished('running', {
		listed: () => phase === 'computing',
		workflow: () => ({
			workflow_run_id: 'w1',
			status: 'running',
			scope: 'required',
			target_phase: 'report_generation',
			phases: [
				workflowPhase('data_preparation', 100, phase === 'preparing' ? 'running' : 'succeeded'),
				workflowPhase('indicator_computation', 200, phase === 'preparing' ? 'blocked' : 'ready'),
				workflowPhase('report_generation', 300, 'blocked')
			]
		})
	});
	const client = new QueryClient();
	const screen = await render(Harness, { client });

	await expect
		.element(screen.getByText("The city's results come back here as soon as the data is prepared."))
		.toBeInTheDocument();
	expect(document.querySelectorAll('[data-slot="skeleton"]').length).toBeGreaterThan(0);
	expect(cta()?.textContent?.trim()).toMatch(/^follow progress$/i);
	expectOneWayForward();
	// The database is held: nothing asks for what it cannot answer.
	const asked = (suffix: string) =>
		get.mock.calls.filter((call) => String(call[0]).endsWith(suffix)).length;
	expect(asked('/city-summary') + asked('/view') + asked('/geojson')).toBe(0);
	const before = asked('/indicators');

	phase = 'computing';
	await client.invalidateQueries({ queryKey: ['project-workflow-state', 'p1'] });

	await expect.poll(() => asked('/indicators')).toBeGreaterThan(before);
	await expect.element(screen.getByText('64.9%')).toBeInTheDocument();
	await expect
		.element(
			screen.getByText('The figures below are from the previous analysis until this run ends.')
		)
		.toBeInTheDocument();
	expect(document.querySelectorAll('[data-slot="skeleton"]')).toHaveLength(0);
	expectOneWayForward();
});
