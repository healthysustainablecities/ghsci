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
// Stub the map so the page renders without MapLibre/WebGL.
vi.mock('$lib/components/results/ResultsMap.svelte', async () => ({
	default: (await import('$lib/test/ResultsMapStub.svelte')).default
}));

import Harness from './AnalysisPageTestHarness.svelte';
import { projectStore } from '$lib/stores/project.svelte';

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
		// The shared staleness verdict. Results render for every status EXCEPT
		// 'missing'; a non-current one only marks them out of date. Defaults to
		// 'current'.
		resultsStatus?: string;
		// Reason codes on the `results` component — what the stale banner names.
		resultsReasonCodes?: string[];
		/** Status reported by GET /runs/{id} for legacy per-phase progress. */
		runStatus?: string;
		workflow?: Record<string, unknown> | null;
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
			const comp = (status: string) => ({ status, run_id: null, reason_codes: [] });
			return Promise.resolve({
				data: {
					project_id: 'p1',
					map_layers: comp(resultsStatus === 'current' ? 'current' : 'stale'),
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
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'Test City' };
});

test('no project open → redirects to the selector', async () => {
	projectStore.id = '';
	wireGet(manifest({}));
	render(Harness, { client: new QueryClient() });
	await expect.poll(() => goto.mock.calls.length).toBeGreaterThan(0);
	expect(goto.mock.calls[0][0]).toBe('/');
});

test('manifest error → shows a load-failure message', async () => {
	wireGet(manifest({}), { layersError: true });
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/could not load results/i)).toBeInTheDocument();
});

test('stale results → still rendered, marked out of date, never redirected away', async () => {
	// The regression this guards: the route used to bounce to /indicators the moment
	// the verdict went non-current, so editing one setting looked like the results
	// had been deleted. They are still stored and still valid for the settings that
	// produced them — which is exactly what a user comparing a before and an after
	// needs on screen.
	wireGet(manifest({ has_data: true, data_state: 'stale', layers: [gridLayer] }), {
		indicators: [densityItem],
		resultsStatus: 'stale'
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-stale-banner')).toBeInTheDocument();
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	expect(goto).not.toHaveBeenCalled();
});

test('stale results → the banner names what changed and offers the update', async () => {
	wireGet(manifest({ has_data: true, data_state: 'stale', layers: [gridLayer] }), {
		indicators: [densityItem],
		resultsStatus: 'stale',
		resultsReasonCodes: ['region_changed', 'population_source_changed']
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByText(/region and population source changed since/i))
		.toBeInTheDocument();
	await expect
		.element(screen.getByRole('button', { name: /update analysis/i }))
		.toBeInTheDocument();
});

test('nothing ever computed → the genuine empty state, still no redirect', async () => {
	// `missing` is the ONLY case that renders nothing — a project that has never
	// produced results, as opposed to one whose results are merely out of date.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [],
		resultsStatus: 'missing'
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/no results yet/i)).toBeInTheDocument();
	expect(goto).not.toHaveBeenCalled();
});

test('a compute in progress → prior results stay on screen', async () => {
	// A run in flight does not delete what was computed before it, so blanking the
	// map for its duration would hide data that is still on disk.
	wireGet(
		manifest({ has_data: true, data_state: 'current', compute_running: true, layers: [gridLayer] }),
		{ indicators: [densityItem], resultsStatus: 'running' }
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	expect(goto).not.toHaveBeenCalled();
});

test('the first computed indicator is auto-selected and offers its export links', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = render(Harness, { client: new QueryClient() });
	// No count default: the sole computed indicator is auto-selected on load.
	await expect
		.element(screen.getByRole('heading', { name: 'Population density' }))
		.toBeInTheDocument();
	// A selected indicator offers CSV/GeoJSON export of its result_set.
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
	// Selection is a click on the rail's list — the list IS the selector now.
	await screen.getByRole('button', { name: /population density/i }).click();

	await expect
		.element(screen.getByText('Preparing the map, summary and distribution.'))
		.toBeInTheDocument();

	resolveValues({ c0: 1000, c1: 3000 });
	await expect.element(screen.getByRole('link', { name: 'CSV' })).toBeInTheDocument();
	await expect
		.element(screen.getByText('Preparing the map, summary and distribution.'))
		.not.toBeInTheDocument();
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

	// Switch to the other metric (its values are still loading).
	// Selection is a click on the rail's list — the list IS the selector now.
	await screen.getByRole('button', { name: /population density/i }).click();

	// Awareness: the loading card is shown during the switch.
	await expect
		.element(screen.getByText('Preparing the map, summary and distribution.'))
		.toBeInTheDocument();
	// Consistency: the map keeps painting the PREVIOUS metric, dimmed (not blank).
	await expect.element(map).toHaveAttribute('data-metric-label', 'Intersection density');
	await expect.element(map).toHaveAttribute('data-pending', 'true');
	await expect.element(map).toHaveAttribute('data-value-count', '2');

	// Atomic swap once the new values arrive: map flips to the new metric, undimmed.
	resolvePop({ c0: 1, c1: 2 });
	await expect.element(map).toHaveAttribute('data-metric-label', 'Population density');
	await expect.element(map).toHaveAttribute('data-pending', 'false');
	await expect
		.element(screen.getByText('Preparing the map, summary and distribution.'))
		.not.toBeInTheDocument();
});

test('a multi-grain metric collapses to one entry + a grain selector that switches grain', async () => {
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

	// The grain selector switches the rendered grain (re-keys values + geometry),
	// keeping the same metric.
	await screen.getByRole('button', { name: 'Sample points' }).click();
	await expect.element(map).toHaveAttribute('data-grain', 'sample_point');
	await expect.element(map).toHaveAttribute('data-value-count', '3');
	await expect.element(map).toHaveAttribute('data-metric-label', 'Access to fresh food market');
});

test('a metric with a region grain shows a city KPI when the City grain is picked', async () => {
	// "Access to X" at grid_cell + region. The grain selector offers City; picking it
	// shows the single city value as a KPI and drops the map's data layer (region is
	// a whole-city number, not a choropleth).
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

	// Switch to the City grain → a KPI with the single city value; the map drops its
	// data layer (region is not a choropleth).
	await screen.getByRole('button', { name: 'City' }).click();
	await expect.element(screen.getByTestId('region-kpi')).toHaveTextContent('82');
	await expect.element(map).toHaveAttribute('data-value-count', '0');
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
	// Auto-selected at rs-1.
	await expect
		.element(screen.getByRole('link', { name: 'CSV' }))
		.toHaveAttribute('href', '/api/v1/projects/p1/indicator-results/rs-1/export?format=csv');

	// Recompute: same slug, NEW result_set id. Re-wire the listing + invalidate it
	// (the app-shell completion bridge does this invalidation in production).
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [{ ...densityItem, result_set_id: 'rs-2' }],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 }, 'rs-2': { c0: 5, c1: 7 } }
	});
	await client.invalidateQueries({ queryKey: ['project-indicators', 'p1'] });

	// The page repoints to rs-2 automatically — no manual reload.
	await expect
		.element(screen.getByRole('link', { name: 'CSV' }))
		.toHaveAttribute('href', '/api/v1/projects/p1/indicator-results/rs-2/export?format=csv');
});

test('a sample_point metric defaults the distribution chart to violin', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [samplePointItem],
		valuesByRsid: { 'rs-sp': { c0: 100, c1: 250, c2: 600 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	// The sole sample_point indicator is auto-selected → the chart defaults to
	// violin. The chart-kind controls now live behind "Options" (they were a
	// permanent row of chrome above a small chart), so open that to read the state.
	await screen.getByText('Options').click();
	await expect
		.element(screen.getByRole('button', { name: 'Violin' }))
		.toHaveAttribute('aria-pressed', 'true');
});

test('region-grain-only indicators → the empty state, not a redirect', async () => {
	// Region-grain (city-mean) indicators aren't map-renderable, so there is still
	// nothing for this view to paint — `hasViewableResults` deliberately tests the
	// map grains only. The page says so in place rather than bouncing the user to
	// another route to find out.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [cityItem]
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/no results yet/i)).toBeInTheDocument();
	expect(goto).not.toHaveBeenCalled();
});

test('the catalog is an always-on list in the rail, with per-metric status', async () => {
	// This REVERSES the previous design, deliberately. The catalog used to be its
	// own destination and the picker hid every unselected metric behind ⌘K, so
	// "which of these has been computed?" needed a different page. The rail answers
	// it in place; the palette is now a shortcut into the same list.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem, samplePointItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByRole('heading', { name: 'Population density' }))
		.toBeInTheDocument();
	await expect.element(screen.getByTestId('indicator-catalog')).toBeInTheDocument();
	// The unselected metric is listed too — no second page to go looking for it.
	await expect.element(screen.getByText(/distance to fresh food/i).first()).toBeInTheDocument();
});

test('default metric follows the first visible picker option, not raw API order', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [samplePointItem, densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });

	await expect
		.element(screen.getByRole('heading', { name: 'Population density' }))
		.toBeInTheDocument();
});

test('the rail list filters by search, and selecting switches the metric', async () => {
	// One list, one search. There used to be a ⌘K palette AND a catalog below it
	// showing the same metrics twice; the palette's search filtered one of them.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem, samplePointItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	// Both computed indicators are listed without opening anything.
	await expect
		.element(screen.getByRole('button', { name: /population density/i }))
		.toBeInTheDocument();
	await expect
		.element(screen.getByRole('button', { name: /distance to fresh food/i }))
		.toBeInTheDocument();
	// Typing filters the list in place.
	await screen.getByTestId('indicator-search').fill('density');
	await expect
		.poll(() => screen.getByRole('button', { name: /distance to fresh food/i }).elements())
		.toHaveLength(0);
	// Selecting the surviving match switches the headline.
	await screen.getByRole('button', { name: /population density/i }).click();
	await expect
		.element(screen.getByRole('heading', { name: 'Population density' }))
		.toBeInTheDocument();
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
	await expect.element(timeline.getByText('Prepare project data')).toBeInTheDocument();
	await expect.element(timeline.getByText('Compute indicators')).toBeInTheDocument();
	await expect.element(timeline.getByText('Generate report')).toBeInTheDocument();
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
	await screen
		.getByTestId('rail-toggle')
		.click()
		.catch(() => {});
	const run = screen.getByRole('button', { name: /run analysis|update analysis/i }).first();
	await run.click();

	await expect.poll(() => post.mock.calls.length, { timeout: 5000 }).toBe(1);
	// And it stays one: the old chain fired on the run reaching a terminal
	// status, so waiting past that point is what would have caught it.
	await new Promise((resolve) => setTimeout(resolve, 300));
	expect(post.mock.calls.length).toBe(1);
});
