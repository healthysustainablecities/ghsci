import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Controllable GET (hoisted so the mock factory can see it).
const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: { GET: get, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
const { goto } = vi.hoisted(() => ({ goto: vi.fn() }));
vi.mock('$app/navigation', () => ({ goto }));
// Stub the map so the page renders without MapLibre/WebGL.
vi.mock('$lib/components/results/ResultsMap.svelte', async () => ({
	default: (await import('$lib/test/ResultsMapStub.svelte')).default
}));

import Harness from './ResultsPageTestHarness.svelte';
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
		data_state: 'fresh',
		last_run: null,
		layers: [],
		...partial
	};
}

// A grid_cell layer with server choropleth metadata (population_total).
const gridLayer = {
	type_slug: 'grid_cell',
	name: 'Grid cells',
	transport: 'geojson',
	count: 3,
	render_as: 'fill',
	color: '#6366f1',
	z_index: 1,
	minzoom: 0,
	cluster: false,
	default_visible: true,
	scenario_aware: false,
	choropleth: { attribute: 'population_total', breaks: [150, 250], min: 100, max: 300 },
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
	} = {}
) {
	get.mockImplementation((path: string, init?: { params?: { path?: Record<string, string> } }) => {
		if (path.endsWith('/layers')) {
			return opts.layersError
				? Promise.resolve({ data: undefined, error: { detail: 'boom' }, response: { status: 500 } })
				: Promise.resolve({ data: m, error: undefined });
		}
		// The indicator catalog+status listing (NOT the /indicator-results values path).
		if (path.endsWith('/indicators')) {
			return Promise.resolve({
				data: { items: opts.indicators ?? [], ingested: true, network_mode: 'walking' },
				error: undefined
			});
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
	is_legacy: false,
	variant_slug: null,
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
	is_legacy: false,
	variant_slug: null,
	computed: true,
	result_set_id: 'rs-sp',
	completed_at: '2026-06-15T00:00:00Z',
	network_mode: 'walking'
};

/** A modern indicator + its computed legacy-v0 twin (a parity pair). */
const modernPairItem: ListItem = {
	slug: 'sp_daily_living_score',
	name: 'Daily living score',
	description: null,
	category: 'walkability',
	result_grain: 'sample_point',
	computation_kind: 'composite',
	value_type: 'numeric',
	unit: 'score',
	parameters_schema: {},
	is_legacy: false,
	variant_slug: 'sp_daily_living_score__legacy',
	computed: true,
	result_set_id: 'rs-modern',
	completed_at: '2026-06-15T00:00:00Z',
	network_mode: 'walking'
};
const legacyPairItem: ListItem = {
	...modernPairItem,
	slug: 'sp_daily_living_score__legacy',
	name: 'Daily living score (legacy)',
	is_legacy: true,
	variant_slug: 'sp_daily_living_score',
	result_set_id: 'rs-legacy'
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
	is_legacy: false,
	variant_slug: null,
	computed: true,
	result_set_id: 'rs-city',
	completed_at: '2026-06-15T00:00:00Z',
	network_mode: 'walking'
};

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	goto.mockReset();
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

test('pipeline running → shows a building state', async () => {
	wireGet(manifest({ pipeline_running: true, data_state: 'building' }));
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/building the project data/i)).toBeInTheDocument();
});

test('no data built → prompts to open Explore', async () => {
	wireGet(manifest({ has_data: false, data_state: 'empty' }));
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/no data has been built/i)).toBeInTheDocument();
	await expect.element(screen.getByRole('link', { name: /open explore/i })).toBeInTheDocument();
});

test('failed build → points the user at Explore', async () => {
	wireGet(
		manifest({
			has_data: false,
			data_state: 'failed',
			last_run: { run_id: 'r0', status: 'failed', error: 'boom' }
		})
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/last data build failed/i)).toBeInTheDocument();
});

test('ready but nothing computed → prompts to compute indicators', async () => {
	// No raw population-count fallback layer: with the data ingested but no indicators
	// computed, the page prompts to compute them rather than showing a count map.
	wireGet(manifest({ has_data: true, data_state: 'fresh', layers: [gridLayer] }));
	const screen = render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByText(/no indicators have been computed yet/i))
		.toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: /compute indicators/i }))
		.toBeInTheDocument();
});

test('the first computed indicator is auto-selected and offers its export links', async () => {
	wireGet(manifest({ has_data: true, data_state: 'fresh', layers: [gridLayer] }), {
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
	wireGet(manifest({ has_data: true, data_state: 'fresh', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesPromiseByRsid: { 'rs-1': delayedValues }
	});
	const screen = render(Harness, { client: new QueryClient() });
	await screen.getByTestId('metric-trigger').click();
	await screen.getByRole('option', { name: /population density/i }).click();

	await expect.element(screen.getByText('Loading indicator values')).toBeInTheDocument();
	await expect.element(screen.getByText('Joining values to the result layer…')).toBeInTheDocument();

	resolveValues({ c0: 1000, c1: 3000 });
	await expect.element(screen.getByRole('link', { name: 'CSV' })).toBeInTheDocument();
	await expect.element(screen.getByText('Loading indicator values')).not.toBeInTheDocument();
});

test('a recompute repoints the selected metric at the new result_set (no reload needed)', async () => {
	// Regression: after an indicator recompute the SAME slug gets a NEW result_set
	// id; the page must follow it (the values endpoint is keyed by id) instead of
	// painting the stale result set until a manual reload.
	const client = new QueryClient();
	wireGet(manifest({ has_data: true, data_state: 'fresh', layers: [gridLayer] }), {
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
	wireGet(manifest({ has_data: true, data_state: 'fresh', layers: [gridLayer] }), {
		indicators: [{ ...densityItem, result_set_id: 'rs-2' }],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 }, 'rs-2': { c0: 5, c1: 7 } }
	});
	await client.invalidateQueries({ queryKey: ['project-indicators', 'p1'] });

	// The page repoints to rs-2 automatically — no manual reload.
	await expect
		.element(screen.getByRole('link', { name: 'CSV' }))
		.toHaveAttribute('href', '/api/v1/projects/p1/indicator-results/rs-2/export?format=csv');
});

test('a recompute over existing results keeps the results + flags them as recomputing', async () => {
	// During a recompute the page must not present the stale values as current: it
	// shows the existing results (no duplicate full-page spinner — the badge has that)
	// with a "recomputing" banner; the values refresh on completion.
	wireGet(
		manifest({ has_data: true, data_state: 'fresh', compute_running: true, layers: [gridLayer] }),
		{ indicators: [densityItem], valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } } }
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/recomputing indicators/i)).toBeInTheDocument();
	// The selected metric still renders (results stay visible, not a blocking notice).
	await expect
		.element(screen.getByRole('heading', { name: 'Population density' }))
		.toBeInTheDocument();
});

test('a first compute (nothing computed yet) shows a computing message, not the run prompt', async () => {
	// During a compute the global top-bar badge shows progress; the page must NOT
	// duplicate it with a full-page spinner, and must not mislead with "run compute".
	wireGet(
		manifest({ has_data: true, data_state: 'fresh', compute_running: true, layers: [gridLayer] }),
		{
			indicators: []
		}
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/your indicators are computing/i)).toBeInTheDocument();
	// No duplicate "Compute indicators" call-to-action while it's already running.
	expect(screen.getByRole('link', { name: /compute indicators/i }).elements()).toHaveLength(0);
});

test('a sample_point metric defaults the distribution chart to violin', async () => {
	wireGet(manifest({ has_data: true, data_state: 'fresh', layers: [gridLayer] }), {
		indicators: [samplePointItem],
		valuesByRsid: { 'rs-sp': { c0: 100, c1: 250, c2: 600 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	// The sole sample_point indicator is auto-selected → the chart defaults to violin.
	await expect
		.element(screen.getByRole('button', { name: 'Violin' }))
		.toHaveAttribute('aria-pressed', 'true');
});

test('comparing legacy shows modern vs legacy-v0 means', async () => {
	wireGet(manifest({ has_data: true, data_state: 'fresh', layers: [gridLayer] }), {
		indicators: [modernPairItem, legacyPairItem],
		valuesByRsid: {
			'rs-modern': { c0: 0.8, c1: 0.6 },
			'rs-legacy': { c0: 0.5, c1: 0.5 }
		}
	});
	const screen = render(Harness, { client: new QueryClient() });
	// The modern↔legacy pair is one renderable row, auto-selected. A computed legacy
	// twin exists → the compare toggle appears; turn it on.
	await screen.getByRole('switch').click();
	await expect.element(screen.getByText('Legacy v0', { exact: true })).toBeInTheDocument();
	// Modern mean (0.8, 0.6) = 0.70; legacy mean (0.5, 0.5) = 0.50.
	await expect.element(screen.getByText('0.70')).toBeInTheDocument();
	await expect.element(screen.getByText('0.50')).toBeInTheDocument();
});

test('region-grain-only indicators → the compute prompt (no map-renderable metric)', async () => {
	// Region-grain (city-mean) indicators aren't map-renderable, and the city summary
	// was removed from /results — so with no per-feature indicators the page prompts.
	wireGet(manifest({ has_data: true, data_state: 'fresh', layers: [gridLayer] }), {
		indicators: [cityItem]
	});
	const screen = render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByText(/no indicators have been computed yet/i))
		.toBeInTheDocument();
});

test('non-selected indicators are not shown until the ⌘K palette is opened', async () => {
	wireGet(manifest({ has_data: true, data_state: 'fresh', layers: [gridLayer] }), {
		indicators: [densityItem, samplePointItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	// The first indicator is auto-selected (its name shows in the header + trigger)…
	await expect
		.element(screen.getByRole('heading', { name: 'Population density' }))
		.toBeInTheDocument();
	// …but OTHER indicators aren't rendered until the palette opens (no always-on list).
	expect(screen.getByText(/distance to fresh food/i).elements()).toHaveLength(0);
});

test('the metric palette opens, filters by search, and selecting switches the metric', async () => {
	wireGet(manifest({ has_data: true, data_state: 'fresh', layers: [gridLayer] }), {
		indicators: [densityItem, samplePointItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = render(Harness, { client: new QueryClient() });
	await screen.getByTestId('metric-trigger').click();
	// Both computed indicators are listed once the palette is open.
	await expect
		.element(screen.getByRole('option', { name: /population density/i }))
		.toBeInTheDocument();
	await expect
		.element(screen.getByRole('option', { name: /distance to fresh food/i }))
		.toBeInTheDocument();
	// Typing filters the list (Command fuzzy-matches value + keywords).
	await screen.getByTestId('metric-search').fill('density');
	await expect.poll(() => screen.getByText(/distance to fresh food/i).elements()).toHaveLength(0);
	// Selecting the surviving match switches the headline.
	await screen.getByRole('option', { name: /population density/i }).click();
	await expect
		.element(screen.getByRole('heading', { name: 'Population density' }))
		.toBeInTheDocument();
});
