import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Controllable GET/POST (hoisted so the mock factory can see it).
const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: { GET: get, POST: post, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
const { goto, replaceState } = vi.hoisted(() => ({ goto: vi.fn(), replaceState: vi.fn() }));
vi.mock('$app/navigation', () => ({ goto, replaceState }));
// A real, drivable address. This page reads `page.url.searchParams` for the
// inspector's `?panel` and the Overview's one-shot `?autorun`, so the address has
// to be settable per test rather than a constant.
vi.mock('$app/state', async () => await import('../pageMock.svelte'));
// Stub the map so the page renders without MapLibre/WebGL.
vi.mock('$lib/components/results/ResultsMap.svelte', async () => ({
	default: (await import('$lib/test/ResultsMapStub.svelte')).default
}));

import Harness from './AnalysisPageTestHarness.svelte';
import { setUrl } from '../pageMock.svelte';
import { projectStore } from '$lib/stores/project.svelte';
import { analysisPanels } from '$lib/stores/analysisPanels.svelte';

/** Run launches only. The page also POSTs `/regions/preview` for the study-area
 *  overlay — that is a read dressed as a POST, not a run, and counting it made
 *  "exactly ONE request" a claim about HTTP verbs rather than about the chain the
 *  server owns. */
const runCalls = () =>
	post.mock.calls.filter((c) => String(c[0]).endsWith('/workflow-runs')) as [
		string,
		{ body: Record<string, unknown> }
	][];

type Manifest = {
	project_id: string;
	scenario_id: string | null;
	version: string | null;
	has_data: boolean;
	pipeline_running: boolean;
	compute_running: boolean;
	data_state: string;
	last_run: { run_id: string; status: string; error: string | null } | null;
	layers: unknown[];
};

function manifest(partial: Partial<Manifest>): Manifest {
	return {
		project_id: 'p1',
		scenario_id: null,
		version: 'h1',
		has_data: false,
		pipeline_running: false,
		compute_running: false,
		data_state: 'current',
		last_run: null,
		layers: [],
		...partial
	};
}

// A grid_cell choropleth layer (classification is client-side; the manifest just
// flags the attribute).
const gridLayer = {
	type_slug: 'grid_cell',
	name: 'Population',
	transport: 'geojson',
	count: 3,
	render_as: 'fill',
	color: '#6366f1',
	z_index: 1,
	minzoom: 0,
	cluster: false,
	default_visible: true,
	scenario_aware: false,
	choropleth_attribute: 'population_total',
	geojson_url: '/x',
	tile_url_template: null
};

// Grid GeoJSON whose features carry the population_total value the card summarises.
const gridGeojson = {
	type: 'FeatureCollection',
	features: [100, 200, 300].map((v, i) => ({
		type: 'Feature',
		geometry: { type: 'Point', coordinates: [0, 0] },
		properties: { _id: `c${i}`, population_total: v }
	}))
};

type ListItem = Record<string, unknown>;

function wireGet(
	m: Manifest,
	opts: {
		layersError?: boolean;
		indicators?: ListItem[];
		values?: Record<string, number>;
		valuesByRsid?: Record<string, Record<string, number>>;
		valuesPromiseByRsid?: Record<string, Promise<Record<string, number>>>;
		// Metric families backing /catalog/metrics. Defaults to one singleton family
		// per indicator (each indicator is its own metric); pass explicitly to group
		// several grains under one family (exercises the grain selector).
		families?: {
			key: string;
			name: string;
			category: string | null;
			default_grain: string;
			grains: { grain: string; slug: string }[];
		}[];
		// The shared validity verdict. Only current results (or the last published
		// generation during indicator recomputation) are consumable.
		resultsStatus?: string;
		// Reason codes on the `results` component.
		resultsReasonCodes?: string[];
		/** Override the data-preparation verdict, which otherwise tracks
		 *  `resultsStatus`. A failure downstream of CURRENT prepared data is a
		 *  different re-run plan from one where preparation itself is suspect. */
		mapLayersStatus?: string;
		/** Status reported by GET /runs/{id} for legacy per-phase progress. */
		runStatus?: string;
		workflow?: Record<string, unknown> | null;
		/** GET /analysis/state fails. The run plan is chosen from that state, so an
		 *  unreadable one must not be treated as any particular verdict. */
		analysisStateError?: boolean;
	} = {}
) {
	const resultsStatus = opts.resultsStatus ?? 'current';
	const resultsReasonCodes = opts.resultsReasonCodes ?? [];
	get.mockImplementation((path: string, init?: { params?: { path?: Record<string, string> } }) => {
		if (path.endsWith('/layers')) {
			return opts.layersError
				? Promise.resolve({ data: undefined, error: { detail: 'boom' }, response: { status: 500 } })
				: Promise.resolve({ data: m, error: undefined });
		}
		if (path.endsWith('/analysis/state')) {
			if (opts.analysisStateError) {
				return Promise.resolve({
					data: undefined,
					error: { detail: 'boom' },
					response: { status: 500 }
				});
			}
			const comp = (status: string) => ({ status, run_id: null, reason_codes: [] });
			return Promise.resolve({
				data: {
					project_id: 'p1',
					map_layers: comp(
						opts.mapLayersStatus ??
							(resultsStatus === 'current' || resultsStatus === 'running' ? 'current' : 'stale')
					),
					indicators: comp(resultsStatus),
					results: { ...comp(resultsStatus), reason_codes: resultsReasonCodes },
					overall_status: resultsStatus,
					reasons: [],
					active_run_id: null
				},
				error: undefined
			});
		}
		if (path.endsWith('/workflow-state')) {
			return Promise.resolve({ data: opts.workflow ?? null, error: undefined });
		}
		// The indicator catalog+status listing (NOT the /indicator-results values path).
		if (path.endsWith('/indicators')) {
			return Promise.resolve({
				data: { items: opts.indicators ?? [], ingested: true, network_mode: 'walking' },
				error: undefined
			});
		}
		// Metric families (the consumption projection the picker + grain selector read).
		if (path.endsWith('/catalog/metrics')) {
			const families =
				opts.families ??
				(opts.indicators ?? []).map((it) => ({
					key: it.slug as string,
					name: it.name as string,
					category: (it.category ?? null) as string | null,
					default_grain: it.result_grain as string,
					grains: [{ grain: it.result_grain as string, slug: it.slug as string }]
				}));
			return Promise.resolve({ data: { items: families }, error: undefined });
		}
		if (path.includes('/values')) {
			// openapi-fetch passes the path TEMPLATE; the real id is in params.path.
			const rsid = init?.params?.path?.result_set_id ?? '';
			const valuesPromise = opts.valuesPromiseByRsid?.[rsid];
			const valuesResponse = (values: Record<string, number>) => ({
				data: {
					result_set_id: rsid,
					indicator_slug: 'x',
					count: Object.keys(values).length,
					values
				},
				error: undefined
			});
			if (valuesPromise) return valuesPromise.then(valuesResponse);
			const values = opts.valuesByRsid?.[rsid] ?? opts.values ?? {};
			return Promise.resolve(valuesResponse(values));
		}
		// Run progress — the chain effect waits on a TERMINAL status here.
		if (path === '/api/v1/runs/{run_id}/tasks') {
			return Promise.resolve({ data: { items: [] }, error: undefined });
		}
		if (path === '/api/v1/runs/{run_id}') {
			return Promise.resolve({
				data: { id: 'r1', status: opts.runStatus ?? 'running', task_counts: null },
				error: undefined
			});
		}
		if (path.includes('/geojson')) return Promise.resolve({ data: gridGeojson, error: undefined });
		if (path.includes('/region'))
			return Promise.resolve({ data: { bbox: [0, 0, 1, 1] }, error: undefined });
		return Promise.resolve({ data: undefined, error: undefined });
	});
}

/** A computed, numeric, grid_cell indicator for the picker. */
const densityItem: ListItem = {
	slug: 'population_per_sqkm',
	name: 'Population density',
	description: null,
	category: 'density',
	result_grain: 'grid_cell',
	computation_kind: 'direct',
	value_type: 'numeric',
	unit: '/km²',
	parameters_schema: {},
	computed: true,
	result_set_id: 'rs-1',
	completed_at: '2026-06-15T00:00:00Z',
	network_mode: 'walking'
};

/** A computed, numeric, sample_point-grain indicator (accessibility distance). */
const samplePointItem: ListItem = {
	slug: 'sp_distance_fresh_food_m',
	name: 'Distance to fresh food',
	description: null,
	category: 'accessibility',
	result_grain: 'sample_point',
	computation_kind: 'direct',
	value_type: 'numeric',
	unit: 'm',
	parameters_schema: {},
	computed: true,
	result_set_id: 'rs-sp',
	completed_at: '2026-06-15T00:00:00Z',
	network_mode: 'walking'
};

/** A computed, numeric, region-grain (Family-5 city mean) indicator. */
const cityItem: ListItem = {
	slug: 'pop_daily_living_access',
	name: 'Daily living access',
	description: null,
	category: 'aggregation',
	result_grain: 'region',
	computation_kind: 'composite',
	value_type: 'numeric',
	unit: 'score',
	parameters_schema: {},
	computed: true,
	result_set_id: 'rs-city',
	completed_at: '2026-06-15T00:00:00Z',
	network_mode: 'walking'
};

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	post.mockReset();
	post.mockResolvedValue({
		data: {
			project_id: 'p1',
			snapshot_id: 's1',
			run_id: 'r1',
			status: 'pending',
			indicator_count: 1
		},
		error: undefined,
		response: { status: 202 }
	});
	goto.mockReset();
	replaceState.mockReset();
	// No intent by default — every test that wants one opts in.
	setUrl('/projects/p1/analysis');
	projectStore.id = 'p1';
	// Readiness-COMPLETE by default. The seed used to be `{ ...config, name }` over
	// `defaultProjectDraft()`, which leaves `country: null` and an unresolved region
	// — 2 of 4. That was fine while this page ignored readiness; now that the run
	// control is gated on it, an incomplete default would disable the button under
	// every test here. The sources in the draft defaults are already complete, so
	// country + a resolved region are the whole difference.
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
	analysisPanels.setRailOpen(true);
	analysisPanels.setActivePanel('distribution');
});

// The "no project open → bounce to the selector" case is NOT tested here any more:
// the guard moved to routes/projects/[project_id]/+layout.svelte, which owns opening
// the project and renders its own dead-end state. A copy on this page could only
// re-assert the layout's behaviour, and the leftover copy it replaced was dead code —
// the layout never renders this page without a project.

test('manifest error → shows a load-failure message', async () => {
	wireGet(manifest({}), { layersError: true });
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/could not load results/i)).toBeInTheDocument();
});

test('invalidated results → withheld from the map, which stays mounted', async () => {
	// The map is the page's shell, so an invalidated generation empties the result
	// surface WITHOUT taking the map down with it — unmounting MapLibre resets the
	// camera and re-raises the reveal curtain.
	wireGet(manifest({ has_data: true, data_state: 'stale', layers: [gridLayer] }), {
		indicators: [densityItem],
		resultsStatus: 'stale'
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	// Withheld = the surface paints nothing. The map itself is never a branch, and
	// the workflow bar — not an overlay on the map — is what names the invalid phase.
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-value-count', '0');
	expect(screen.getByText(/these results are out of date/i).query()).toBeNull();
	expect(goto).not.toHaveBeenCalled();
});

test('invalidated results → workflow bar identifies the phase that must run again', async () => {
	wireGet(manifest({ has_data: true, data_state: 'stale', layers: [gridLayer] }), {
		indicators: [densityItem],
		resultsStatus: 'stale',
		resultsReasonCodes: ['region_changed', 'population_source_changed']
	});
	const screen = render(Harness, { client: new QueryClient() });
	const workflow = screen.getByTestId('workflow-status-bar');
	await expect.element(workflow.getByText('Compute indicators')).toBeInTheDocument();
	await expect.element(workflow.getByText('Out of date').first()).toBeInTheDocument();
	await expect
		.element(workflow.getByRole('button', { name: /update analysis/i }))
		.toBeInTheDocument();
});

test('incomplete setup → the run is blocked and the page says which section is missing', async () => {
	// Arriving here incomplete is a real path: a deep link, a bookmark, or the top
	// bar's run badge. The button used to be enabled and the request went out for
	// the backend to reject, with nothing on screen naming the gap.
	projectStore.config = { ...projectStore.config, region: { kind: 'place' } };
	wireGet(manifest({ has_data: false }), { indicators: [], resultsStatus: 'missing' });
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Setup incomplete')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: /go to region/i }))
		.toHaveAttribute('href', '/projects/p1/settings/region');
	await expect
		.element(
			screen.getByTestId('workflow-status-bar').getByRole('button', { name: /run analysis/i })
		)
		.toBeDisabled();
});

test('complete setup → no blocking banner', async () => {
	wireGet(manifest({ has_data: false }), { indicators: [], resultsStatus: 'missing' });
	const screen = render(Harness, { client: new QueryClient() });
	expect(screen.getByText('Setup incomplete').query()).toBeNull();
});

test('nothing ever computed → an unpainted map, still no redirect', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [],
		resultsStatus: 'missing'
	});
	const screen = render(Harness, { client: new QueryClient() });
	// No overlay text: the map keeps showing the study area and the workflow bar
	// states what has run. The page must still not bounce the user elsewhere.
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-value-count', '0');
	expect(goto).not.toHaveBeenCalled();
});

test('a compute in progress → the map stays, the in-flight output does not', async () => {
	// INVERTED, deliberately. This used to assert prior results stayed PAINTED
	// mid-run, on the argument that publication is atomic. It isn't, for this
	// listing: the catalog reads committed result sets per slug, so mid-run it is a
	// mixture of the generation being replaced and the one replacing it, and a
	// selected metric's numbers change under the user.
	//
	// The map itself never goes away — that is the stronger guarantee this replaces
	// it with.
	wireGet(
		manifest({ has_data: true, data_state: 'current', compute_running: true, layers: [gridLayer] }),
		{ indicators: [densityItem], resultsStatus: 'running' }
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	expect(screen.getByText(/computing indicators/i).query()).toBeNull();
	// Selection is withheld while this phase owns the output; progress remains in
	// the workflow bar and the map shell stays stable.
	await expect.element(screen.getByRole('button', { name: 'Select indicator' })).toBeDisabled();
	expect(goto).not.toHaveBeenCalled();
});

test('a report generation in progress → the settled results view is untouched', async () => {
	// `running` is not the test — the INDICATORS component is. Report generation is
	// also a running phase, and gating on the coarse flag would blank a results view
	// that is perfectly settled.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 },
		workflow: {
			workflow_run_id: 'w1',
			status: 'running',
			scope: 'required',
			target_phase: 'report_generation',
			phases: [
				{
					id: 'p-report',
					phase_key: 'report_generation',
					position: 300,
					status: 'running',
					tasks_total: 1,
					tasks_succeeded: 0,
					warning_count: 0,
					freshness: 'stale'
				}
			]
		}
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Population density').first()).toBeInTheDocument();
	expect(screen.getByText(/computing indicators/i).query()).toBeNull();
});

test('a data preparation in progress → the map is mounted before anything is built', async () => {
	// The backend serves no layers during a rebuild it has no prior build for, and
	// the region query is gated off — the exact combination that used to leave the
	// reveal curtain up forever once the map became unconditional.
	wireGet(manifest({ has_data: false, data_state: 'running', pipeline_running: true }), {
		indicators: [],
		resultsStatus: 'running'
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	expect(screen.getByText(/building input layers/i).query()).toBeNull();
	// The deadlock this pins: MapCamera reveals on a successful fit OR on `!loading`
	// with no bounds, and NEITHER when loading is true with nothing to frame. The
	// region query is disabled here, and a disabled TanStack query reports
	// `isPending` for ever — so reading `loading` off `isPending` would leave the
	// curtain over the map for the whole rebuild. See mapCamera.svelte.test.ts.
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-region-loading', 'false');
});

test('a failed run → diagnostics ride a banner, not the surface', async () => {
	wireGet(
		manifest({
			has_data: true,
			data_state: 'failed',
			layers: [gridLayer],
			last_run: {
				run_id: 'failed-run',
				status: 'failed',
				error: 'FATAL Error: internal database detail'
			}
		}),
		{
			indicators: [densityItem],
			resultsStatus: 'failed'
		}
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	await expect.element(screen.getByText('Analysis stopped')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('button', { name: /view diagnostics/i }))
		.toBeInTheDocument();
	expect(screen.getByText(/internal database detail/i).query()).toBeNull();
});

test('the map element survives a run reaching a terminal state', async () => {
	// The whole point of the change: same DOM node before and after, so MapLibre is
	// never re-created and the camera, the curtain and the fit are never reset.
	wireGet(
		manifest({ has_data: true, data_state: 'current', compute_running: true, layers: [gridLayer] }),
		{ indicators: [densityItem], resultsStatus: 'running' }
	);
	const client = new QueryClient();
	const screen = render(Harness, { client });
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	const during = await screen.getByTestId('results-map').element();

	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	await client.invalidateQueries();
	await expect.element(screen.getByText('Population density').first()).toBeInTheDocument();

	expect(await screen.getByTestId('results-map').element()).toBe(during);
});

test('the first computed indicator is auto-selected in the compact selector', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = render(Harness, { client: new QueryClient() });
	// No count default: the sole computed indicator is auto-selected on load.
	await expect
		.element(screen.getByRole('button', { name: 'Select indicator' }))
		.toHaveTextContent('Population density');
	await expect
		.element(screen.getByTestId('distribution-panel'))
		.toHaveAttribute('aria-busy', 'false');
	await expect
		.element(screen.getByRole('link', { name: 'CSV' }))
		.toHaveAttribute('href', '/api/v1/projects/p1/indicator-results/rs-1/export?format=csv');
	await expect
		.element(screen.getByRole('link', { name: 'GeoJSON' }))
		.toHaveAttribute('href', '/api/v1/projects/p1/indicator-results/rs-1/export?format=geojson');
});

test('picking an indicator shows a loading state while values are fetched', async () => {
	let resolveValues: (values: Record<string, number>) => void = () => {};
	const delayedValues = new Promise<Record<string, number>>((resolve) => {
		resolveValues = resolve;
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesPromiseByRsid: { 'rs-1': delayedValues }
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByTestId('distribution-panel'))
		.toHaveAttribute('aria-busy', 'true');

	resolveValues({ c0: 1000, c1: 3000 });
	await expect
		.element(screen.getByTestId('distribution-panel'))
		.toHaveAttribute('aria-busy', 'false');
});

test('switching metrics keeps the previous map frame (dimmed) + shows loading, then swaps atomically', async () => {
	// Two computed grid_cell metrics. The auto-selected one (intersection_density sorts
	// first in the catalog family order) loads immediately; the switch TARGET
	// (population density) is delayed so we can observe the switch window. Regression
	// for: during a switch the map must NOT blank and the legend must NOT collapse — the
	// previous frame stays (dimmed) — AND the loading card must still show so the user
	// always sees a new indicator is loading.
	const densityItem2: ListItem = {
		...densityItem,
		slug: 'intersection_density',
		name: 'Intersection density',
		result_set_id: 'rs-2'
	};
	let resolvePop: (values: Record<string, number>) => void = () => {};
	const delayedPop = new Promise<Record<string, number>>((resolve) => {
		resolvePop = resolve;
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem, densityItem2],
		valuesByRsid: { 'rs-2': { c0: 5, c1: 9 } }, // intersection density (auto-selected)
		valuesPromiseByRsid: { 'rs-1': delayedPop } // population density (switch target)
	});
	const screen = render(Harness, { client: new QueryClient() });

	// The auto-selected metric loads and paints (map not dimmed).
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-metric-label', 'Intersection density');
	await expect.element(map).toHaveAttribute('data-pending', 'false');

	// Switch to the other metric through the compact on-demand selector.
	await screen.getByRole('button', { name: 'Select indicator' }).click();
	await screen.getByText('Population density', { exact: true }).last().click();

	// Awareness: the loading card is shown during the switch.
	await expect
		.element(screen.getByTestId('distribution-panel'))
		.toHaveAttribute('aria-busy', 'true');
	// Consistency: the map keeps painting the PREVIOUS metric, dimmed (not blank).
	await expect.element(map).toHaveAttribute('data-metric-label', 'Intersection density');
	await expect.element(map).toHaveAttribute('data-pending', 'true');
	await expect.element(map).toHaveAttribute('data-value-count', '2');

	// Atomic swap once the new values arrive: map flips to the new metric, undimmed.
	resolvePop({ c0: 1, c1: 2 });
	await expect.element(map).toHaveAttribute('data-metric-label', 'Population density');
	await expect.element(map).toHaveAttribute('data-pending', 'false');
	await expect
		.element(screen.getByTestId('distribution-panel'))
		.toHaveAttribute('aria-busy', 'false');
});

test('a multi-grain metric collapses to one entry and uses its configured default grain', async () => {
	// "Access to fresh food market" exists at sample_point AND grid_cell. The catalog
	// projection groups them into one family, so the picker shows ONE entry and a grain
	// selector switches between them — instead of two confusing per-grain rows.
	const gridAccess: ListItem = {
		...densityItem,
		slug: 'pct_access_500m_fresh_food_market_score',
		name: 'Population-share with sample-point access to fresh food market',
		category: 'aggregation',
		result_grain: 'grid_cell',
		result_set_id: 'rs-grid'
	};
	const spAccess: ListItem = {
		...densityItem,
		slug: 'sp_access_fresh_food_market_score',
		name: 'Sample-point access to fresh food market',
		category: 'accessibility',
		result_grain: 'sample_point',
		result_set_id: 'rs-sp'
	};
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [gridAccess, spAccess],
		families: [
			{
				key: 'sp_access_fresh_food_market_score',
				name: 'Access to fresh food market',
				category: 'accessibility',
				default_grain: 'grid_cell',
				grains: [
					{ grain: 'sample_point', slug: 'sp_access_fresh_food_market_score' },
					{ grain: 'grid_cell', slug: 'pct_access_500m_fresh_food_market_score' }
				]
			}
		],
		valuesByRsid: { 'rs-grid': { c0: 10, c1: 20 }, 'rs-sp': { c0: 1, c1: 2, c2: 3 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');

	// One picker entry (the clean family name); defaults to the choropleth grain.
	await expect.element(map).toHaveAttribute('data-metric-label', 'Access to fresh food market');
	await expect.element(map).toHaveAttribute('data-grain', 'grid_cell');
	await expect.element(map).toHaveAttribute('data-value-count', '2');

	// Grain is implementation/configuration detail in this compact workspace; no
	// second selector competes with the indicator picker.
	expect(screen.getByRole('button', { name: 'Sample points' }).query()).toBeNull();
});

test('region grains stay out of the map selector and city summary uses the map surface', async () => {
	const gridAccess: ListItem = {
		...densityItem,
		slug: 'pct_access_500m_x_score',
		name: 'Population-share with sample-point access to X',
		category: 'aggregation',
		result_grain: 'grid_cell',
		result_set_id: 'rs-grid'
	};
	const regionAccess: ListItem = {
		...densityItem,
		slug: 'pop_pct_access_500m_x_score',
		name: 'Population-weighted regional access to X',
		category: 'aggregation',
		result_grain: 'region',
		result_set_id: 'rs-region'
	};
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [gridAccess, regionAccess],
		families: [
			{
				key: 'access_x',
				name: 'Access to X',
				category: 'accessibility',
				default_grain: 'grid_cell',
				grains: [
					{ grain: 'grid_cell', slug: 'pct_access_500m_x_score' },
					{ grain: 'region', slug: 'pop_pct_access_500m_x_score' }
				]
			}
		],
		valuesByRsid: { 'rs-grid': { c0: 10, c1: 20 }, 'rs-region': { r0: 82 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');

	// Defaults to the choropleth grain (a map with data).
	await expect.element(map).toHaveAttribute('data-grain', 'grid_cell');
	await expect.element(map).toHaveAttribute('data-value-count', '2');

	// Region is not a map-grain option. City summary derives one explicit aggregate
	// from the selected grid surface instead of mixing a separate region result into
	// the distribution control.
	expect(screen.getByRole('button', { name: 'City' }).query()).toBeNull();
	await screen.getByRole('tab', { name: 'City summary' }).click();
	await expect.element(screen.getByTestId('city-summary-panel')).toHaveTextContent('15');
	await expect
		.element(screen.getByTestId('city-summary-panel'))
		.toHaveTextContent(/unweighted mean across 2 grid cells/i);
});

test('a recompute repoints the selected metric at the new result_set (no reload needed)', async () => {
	// Regression: after an indicator recompute the SAME slug gets a NEW result_set
	// id; the page must follow it (the values endpoint is keyed by id) instead of
	// painting the stale result set until a manual reload.
	const client = new QueryClient();
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem], // result_set_id 'rs-1'
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 }, 'rs-2': { c0: 5, c1: 7 } }
	});
	const screen = render(Harness, { client });
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-value-count', '2');

	// Recompute: same slug, NEW result_set id. Re-wire the listing + invalidate it
	// (the app-shell completion bridge does this invalidation in production).
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [{ ...densityItem, result_set_id: 'rs-2' }],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 }, 'rs-2': { c0: 5, c1: 7 } }
	});
	await client.invalidateQueries({ queryKey: ['project-indicators', 'p1'] });

	// The page repoints to rs-2 automatically — no manual reload. Its city summary
	// reads the replacement values (mean 6), not the old generation (mean 2000).
	await screen.getByRole('tab', { name: 'City summary' }).click();
	await expect.element(screen.getByTestId('city-summary-panel')).toHaveTextContent('6');
});

test('a sample_point metric defaults the distribution chart to violin', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [samplePointItem],
		valuesByRsid: { 'rs-sp': { c0: 100, c1: 250, c2: 600 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	// The sole sample-point indicator is auto-selected and the simplified plot
	// keeps its appropriate default without exposing permanent chart chrome.
	await expect
		.element(screen.getByTestId('distribution-chart'))
		.toHaveAttribute('data-kind', 'violin');
});

test('region-grain-only indicators → an unpainted map, not a redirect', async () => {
	// Region-grain (city-mean) indicators aren't map-renderable, so there is still
	// nothing for this view to paint — `hasViewableResults` deliberately tests the
	// map grains only. The page stays put rather than bouncing the user to another
	// route to find that out.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [cityItem]
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-value-count', '0');
	expect(goto).not.toHaveBeenCalled();
});

test('the rail uses a compact selector rather than an always-on catalog', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem, samplePointItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('indicator-selector')).toBeInTheDocument();
	expect(screen.getByTestId('indicators-catalog').query()).toBeNull();
	// The list is revealed only on demand.
	expect(screen.getByText(/distance to fresh food/i).query()).toBeNull();
	await screen.getByRole('button', { name: 'Select indicator' }).click();
	await expect.element(screen.getByText(/distance to fresh food/i)).toBeInTheDocument();
});

// Reading the inputs an indicator was computed from means getting the indicator
// off the top of them — without losing the selection, which is what re-picking it
// afterwards would cost.
test('the indicator surface can be hidden without clearing the selection', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });

	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-visible', 'true');

	await screen.getByRole('button', { name: 'Hide indicator layer' }).click();
	await expect.element(map).toHaveAttribute('data-visible', 'false');
	await expect
		.element(screen.getByRole('button', { name: 'Select indicator' }))
		.toHaveTextContent('Population density');

	await screen.getByRole('button', { name: 'Show indicator layer' }).click();
	await expect.element(map).toHaveAttribute('data-visible', 'true');
});

test('default metric follows the first visible picker option, not raw API order', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [samplePointItem, densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });

	await expect
		.element(screen.getByRole('button', { name: 'Select indicator' }))
		.toHaveTextContent('Population density');
});

test('the compact selector filters on demand and switches the metric', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem, samplePointItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	await screen.getByRole('button', { name: 'Select indicator' }).click();
	await screen.getByTestId('indicator-search').fill('density');
	await expect.poll(() => screen.getByText(/distance to fresh food/i).elements()).toHaveLength(0);
	await screen.getByText('Population density', { exact: true }).last().click();
	await expect
		.element(screen.getByRole('button', { name: 'Select indicator' }))
		.toHaveTextContent('Population density');
});

test('the workflow bar keeps data preparation visible after indicators are recomputed', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } },
		workflow: {
			workflow_run_id: 'wf-indicators',
			status: 'succeeded',
			scope: 'phase_only',
			target_phase: 'indicator_computation',
			phases: [
				{
					id: 'ph-indicators',
					phase_key: 'indicator_computation',
					position: 200,
					status: 'succeeded',
					tasks_total: 1,
					tasks_succeeded: 1,
					warning_count: 0,
					error: null,
					freshness: 'current'
				}
			]
		}
	});

	const screen = render(Harness, { client: new QueryClient() });
	const timeline = screen.getByTestId('workflow-status-bar');
	await expect.element(timeline.getByText('Prepare data')).toBeInTheDocument();
	await expect.element(timeline.getByText('Compute indicators')).toBeInTheDocument();
	await expect.element(timeline.getByText('Generate report')).toBeInTheDocument();
});

test('running data preparation alone does not auto-run descendants', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });

	await screen.getByRole('button', { name: 'Choose workflow run' }).click();
	await screen.getByRole('menuitem', { name: /run data preparation/i }).click();

	await expect.poll(() => runCalls().length).toBe(1);
	expect(post).toHaveBeenCalledWith('/api/v1/projects/{project_id}/workflow-runs', {
		// Every command carries a fresh idempotency key, so a double-submit replays
		// the first answer instead of colliding with it. The VALUE is random by
		// design; that one is sent at all is the assertion.
		params: {
			path: { project_id: 'p1' },
			header: { 'Idempotency-Key': expect.any(String) }
		},
		body: {
			scope: 'phase_only',
			start_phase: 'data_preparation',
			target_phase: 'data_preparation',
			stop_after_phase: false,
			recompute_policy: 'always',
			source_update_mode: 'use_available'
		}
	});
});

test('checking source updates is explicit and revalidates without forcing downloads', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });

	await screen.getByRole('button', { name: 'Choose workflow run' }).click();
	await screen.getByRole('menuitem', { name: /check for source updates/i }).click();

	await expect.poll(() => runCalls().length).toBe(1);
	expect(post).toHaveBeenCalledWith('/api/v1/projects/{project_id}/workflow-runs', {
		// Every command carries a fresh idempotency key, so a double-submit replays
		// the first answer instead of colliding with it. The VALUE is random by
		// design; that one is sent at all is the assertion.
		params: {
			path: { project_id: 'p1' },
			header: { 'Idempotency-Key': expect.any(String) }
		},
		body: {
			scope: 'through_descendants',
			start_phase: 'data_preparation',
			target_phase: 'report_generation',
			stop_after_phase: false,
			recompute_policy: 'always',
			source_update_mode: 'check_for_updates'
		}
	});
});

// Freshness comes from PUBLISHED outputs, and a failed attempt publishes nothing —
// so the previous generation stays `current`, a `required` plan comes back empty,
// and the server answers "nothing to do" over a visibly broken workflow. The retry
// therefore requests unconditional recomputation and names where to start.
test('after a failure the retry forces from the failed phase, not a required plan', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } },
		resultsStatus: 'failed',
		// Preparation succeeded; only indicator computation broke.
		mapLayersStatus: 'current'
	});
	const screen = render(Harness, { client: new QueryClient() });

	await screen.getByRole('button', { name: /run again/i }).click();

	await expect.poll(() => runCalls().length).toBe(1);
	expect(post).toHaveBeenCalledWith('/api/v1/projects/{project_id}/workflow-runs', {
		// Every command carries a fresh idempotency key, so a double-submit replays
		// the first answer instead of colliding with it. The VALUE is random by
		// design; that one is sent at all is the assertion.
		params: {
			path: { project_id: 'p1' },
			header: { 'Idempotency-Key': expect.any(String) }
		},
		body: {
			scope: 'through_descendants',
			start_phase: 'indicator_computation',
			target_phase: 'report_generation',
			stop_after_phase: false,
			recompute_policy: 'always',
			source_update_mode: 'use_available'
		}
	});
});

test('a retry whose prepared data is not current restarts one phase back', async () => {
	// `assert_prerequisites_current` rejects a start_phase with a stale
	// prerequisite, so naming the failed phase here would 409 instead of running.
	wireGet(manifest({ has_data: true, data_state: 'stale', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } },
		resultsStatus: 'failed'
	});
	const screen = render(Harness, { client: new QueryClient() });

	await screen.getByRole('button', { name: /run again/i }).click();

	await expect.poll(() => runCalls().length).toBe(1);
	expect(runCalls()[0][1].body.start_phase).toBe('data_preparation');
	expect(runCalls()[0][1].body.recompute_policy).toBe('always');
});

test('one Run analysis click sends exactly ONE request — the server owns the chain', async () => {
	// The inverse of the test that used to be here.
	//
	// That one asserted the page fired a SECOND POST after the ingest finished,
	// because reaching `current` from scratch took two runs and the browser had
	// to drive the second. Its own preamble recorded why it existed: the chain
	// had once been deleted silently, and nothing failed.
	//
	// The server owns the sequence now, so a second POST from here would be a
	// regression, not a feature — it would mean two workflows racing for one
	// project, which the control plane's one-active-workflow index would reject
	// anyway. Asserting exactly one is what keeps the browser out of it.
	wireGet(manifest({ has_data: true, data_state: 'stale', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } },
		resultsStatus: 'stale',
		runStatus: 'succeeded'
	});
	// One workflow, planning both phases. The client is told what was planned,
	// not asked to drive it.
	post.mockResolvedValue({
		data: {
			workflow_run_id: 'wf-1',
			status: 'running',
			scope: 'required',
			target_phase: 'indicator_computation',
			phases: [
				{ id: 'ph-1', phase_key: 'data_preparation', position: 100, status: 'ready' },
				{ id: 'ph-2', phase_key: 'indicator_computation', position: 200, status: 'blocked' }
			]
		},
		error: undefined,
		response: { status: 202 }
	});

	const screen = render(Harness, { client: new QueryClient() });
	const run = screen.getByRole('button', { name: /run analysis|update analysis/i }).first();
	await run.click();

	await expect.poll(() => runCalls().length, { timeout: 5000 }).toBe(1);
	// And it stays one: the old chain fired on the run reaching a terminal
	// status, so waiting past that point is what would have caught it.
	await new Promise((resolve) => setTimeout(resolve, 300));
	expect(runCalls().length).toBe(1);
});

// --- the Overview's one-shot run intent -------------------------------------
//
// The Overview's CTA used to be a link that only navigated, so starting an
// analysis cost two clicks on two buttons that did not even say the same words.
// It now lands here with `?autorun=1` and this page executes it — the Overview
// still sends no request of its own.

test('arriving with the run intent starts the workflow — no second click', async () => {
	setUrl('/projects/p1/analysis?autorun=1');
	wireGet(manifest({}), { resultsStatus: 'missing' });

	render(Harness, { client: new QueryClient() });

	await expect.poll(() => runCalls().length).toBe(1);
	// The intent is spent on arrival: the address it leaves behind carries no
	// `autorun`, and it replaces its history entry, so neither a reload nor Back
	// can fire the run a second time.
	const [url, opts] = goto.mock.calls.at(-1) as [URL, { replaceState?: boolean }];
	expect(new URL(url).searchParams.has('autorun')).toBe(false);
	expect(opts.replaceState).toBe(true);
});

test('the run intent is spent once, however many times the effect re-runs', async () => {
	// The whole reason the sentinel is a plain `let` and not `$state`. This effect
	// reads the analysis state, the workflow state and the address, all of which
	// change while a run starts.
	setUrl('/projects/p1/analysis?autorun=1');
	wireGet(manifest({}), { resultsStatus: 'missing' });

	render(Harness, { client: new QueryClient() });

	await expect.poll(() => runCalls().length).toBe(1);
	await new Promise((resolve) => setTimeout(resolve, 400));
	expect(runCalls().length).toBe(1);
});

test('the intent waits for the analysis state, then sends the plan that state implies', async () => {
	// The race the gate exists for. `analysisState` resolves a tick after mount, so
	// an ungated effect fires while `overall_status` is still undefined — which
	// makes `rerunStartPhase` null and sends a bare required plan. The server would
	// answer that with an empty plan and the user would be told "nothing to run"
	// over a workflow they had just asked to restart.
	setUrl('/projects/p1/analysis?autorun=1');
	wireGet(manifest({ has_data: true, data_state: 'stale', layers: [gridLayer] }), {
		indicators: [densityItem],
		resultsStatus: 'failed',
		mapLayersStatus: 'current'
	});

	render(Harness, { client: new QueryClient() });

	await expect.poll(() => runCalls().length).toBe(1);
	expect(runCalls()[0][1].body.start_phase).toBe('indicator_computation');
	expect(runCalls()[0][1].body.recompute_policy).toBe('always');
});

test('a run already in flight is followed, not restarted', async () => {
	// Arriving on a stale CTA, or on a run someone else started. POSTing here would
	// answer a perfectly healthy workflow with a red 409 naming a raw uuid.
	setUrl('/projects/p1/analysis?autorun=1');
	wireGet(manifest({ has_data: true, layers: [gridLayer] }), {
		indicators: [densityItem],
		resultsStatus: 'running',
		workflow: {
			workflow_run_id: 'wf-live',
			status: 'running',
			scope: 'required',
			target_phase: 'indicator_computation',
			phases: [{ id: 'ph-1', phase_key: 'data_preparation', position: 100, status: 'running' }]
		}
	});

	const screen = render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByRole('button', { name: /cancel/i })).toBeInTheDocument();
	expect(runCalls().length).toBe(0);
});

test('setup incomplete refuses the intent rather than queueing it', async () => {
	setUrl('/projects/p1/analysis?autorun=1');
	// Back to the draft defaults: country null and an unresolved region, i.e. 2 of 4.
	projectStore.config = { ...projectStore.config, country: null };
	wireGet(manifest({}), { resultsStatus: 'missing' });

	const screen = render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText(/setup incomplete/i)).toBeInTheDocument();
	expect(runCalls().length).toBe(0);
	// Still spent: a reload must not retry a command the project cannot accept.
	const [url] = goto.mock.calls.at(-1) as [URL];
	expect(new URL(url).searchParams.has('autorun')).toBe(false);
});

test('an unreadable project state does not swallow the command silently', async () => {
	// Holding forever would be indistinguishable from the two-click bug being fixed,
	// so the query erroring is one of the two bounded exits.
	setUrl('/projects/p1/analysis?autorun=1');
	wireGet(manifest({}), { analysisStateError: true });

	// Retries off: the exit is bounded BY the retries being exhausted, so the real
	// app waits them out and this test would only be waiting on backoff.
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(Harness, { client });

	await expect.poll(() => goto.mock.calls.length).toBeGreaterThan(0);
	expect(runCalls().length).toBe(0);
});
