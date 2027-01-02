import { render } from 'vitest-browser-svelte';
import { saveOpenTopics } from '#lib/stores/openTopics.js';
import { TOPIC_KEYS } from '#lib/test/topics.js';
import { beforeEach, expect, onTestFinished, test, vi } from 'vitest';
import { page } from 'vitest/browser';
import { QueryClient } from '@tanstack/svelte-query';
import { tick } from 'svelte';
import { toast } from 'svelte-sonner';
import { MAP_DEFAULTS } from '#lib/components/map/mapDefaults.js';

// Controllable GET/POST (hoisted so the mock factory can see it).
const { get, post, put, apiFetch } = vi.hoisted(() => ({
	get: vi.fn(),
	post: vi.fn(),
	put: vi.fn().mockResolvedValue({ error: undefined }),
	apiFetch: vi.fn()
}));
vi.mock('#lib/api/client.js', () => ({
	// The rasters' TileJSON.
	apiFetch,
	api: { GET: get, POST: post, PUT: put }
}));
// The value summary is a raw-fetch module, not the openapi client — mock it at the
// module seam and keep driving it from the same Record fixtures via `wireGet`. The
// legend's class counts come from the same module; every cell lands in one class.
const { fetchSummary, fetchClasses } = vi.hoisted(() => ({
	fetchSummary: vi.fn(),
	fetchClasses: vi.fn((_projectId: string, rsid: string, breaks: readonly number[]) =>
		Promise.resolve({
			resultSetId: rsid,
			breaks: [...breaks],
			cells: [...breaks.map(() => 0), 1],
			population: null
		})
	)
}));
vi.mock('#lib/api/valuesTransport.js', () => ({
	fetchValueSummary: fetchSummary,
	fetchValueClasses: fetchClasses
}));
const { goto, replaceState } = vi.hoisted(() => ({ goto: vi.fn(), replaceState: vi.fn() }));
vi.mock('$app/navigation', () => ({ goto, replaceState }));
// A real, drivable address. This page reads `page.url.searchParams` for the
// run panel's `?panel` and the Overview's one-shot `?autorun`, so the address has
// to be settable per test rather than a constant.
vi.mock('$app/state', async () => await import('../pageMock.svelte'));
// Stub the map so the page renders without MapLibre/WebGL.
vi.mock('#lib/components/results/ResultsMap.svelte', async () => ({
	default: (await import('#lib/test/ResultsMapStub.svelte')).default
}));

import Harness from './AnalysisPageTestHarness.svelte';
import { scaleColours } from '#lib/colours/index.js';
import { setShallowUrl, setUrl } from '../pageMock.svelte';
import { createAppQueryClient } from '#lib/api/queryClient.js';
import { ApiProblemError } from '#lib/api/submit.js';
import { currentRun } from '#lib/workflow/currentRun.svelte.js';
import { projectStore } from '#lib/stores/project.svelte.js';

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

// The Population layer, a choropleth of the grid (classification is client-side; the manifest just
// flags the attribute).
const gridLayer = {
	id: 'population',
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

type AccessQuery = {
	threshold_m?: number;
	unit?: string;
	statistic?: string;
	breaks?: number[];
};

function wireGet(
	m: Manifest,
	opts: {
		layersError?: boolean;
		indicators?: ListItem[];
		values?: Record<string, number>;
		valuesByRsid?: Record<string, Record<string, number>>;
		valuesPromiseByRsid?: Record<string, Promise<Record<string, number>>>;
		// Published metrics backing /projects/{id}/metrics (shown unless they say). Defaults to one singleton metric
		// per indicator; pass explicitly to put a map surface and a city figure under
		// one metric. Shape must match `PublishedMetric` — a mock that drifts from the
		// real payload is how a page-level suite goes green against a contract the
		// server no longer serves.
		/** Metric keys the project hides (display: 'hidden'). */
		hidden?: string[];
		families?: {
			key: string;
			label: string;
			summary: string;
			unit_label: string;
			topic: string;
			topic_label: string;
			grains: {
				grain: string;
				slug: string;
				label: string;
				unit_label: string;
				basis_note: string;
				shared_squares?: boolean;
			}[];
			display?: 'shown' | 'hidden';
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
		/** `affected` on the indicators component of /analysis/state. */
		indicatorsAffected?: Record<string, unknown>[];
		/** The workspace's `reports`; none by default. */
		reports?: { status: string; items: Record<string, unknown>[] };
		/** GET /area-summary. */
		areaSummary?: Record<string, unknown>;
		/** Single-row summaries from the listed region result sets. */
		cityFigures?: { slug: string; value: number }[];
		/** GET /projects/{id}/workflow-runs: the run history, newest first. */
		history?: Record<string, unknown>[];
		/** GET /workflow-runs/{id} by id; else the `workflow`. */
		runDetails?: Record<string, Record<string, unknown>>;
		/** GET /access/{key}/view, from its query. */
		accessView?: (query: AccessQuery, key: string) => Record<string, unknown>;
	} = {}
) {
	const resultsStatus = opts.resultsStatus ?? 'current';
	const resultsReasonCodes = opts.resultsReasonCodes ?? [];
	get.mockImplementation(
		(
			path: string,
			init?: { params?: { path?: Record<string, string>; query?: Record<string, unknown> } }
		) => {
			if (path.endsWith('/workspace')) {
				if (opts.layersError) {
					return Promise.resolve({
						data: undefined,
						error: { detail: 'boom' },
						response: { status: 500 }
					});
				}
				const artifactStatus = (status: string) =>
					status === 'current'
						? 'available'
						: status === 'running'
							? 'updating'
							: status === 'stale' || status === 'failed'
								? status
								: 'absent';
				const descriptors = (opts.indicators ?? [])
					.filter((item) => item.computed && item.result_set_id)
					.map((item) => ({
						slug: item.slug,
						name: item.name,
						description: item.description ?? null,
						category: item.category ?? null,
						result_grain: item.result_grain,
						computation_kind: item.computation_kind,
						value_type: item.value_type,
						unit: item.unit ?? null,
						aggregation_method: item.aggregation_method ?? null,
						result_set_id: item.result_set_id,
						completed_at: item.completed_at ?? null,
						network_mode: item.network_mode ?? 'walking',
						distribution: item.distribution ?? null,
						access_key: item.access_key ?? null,
						opens_areas: item.opens_areas ?? false,
						// The server names the raster by the result set; `null` until written.
						raster_url:
							item.raster_url === undefined
								? `/r/${item.slug}/${item.result_set_id}.json`
								: item.raster_url
					}));
				const mapStatus =
					opts.mapLayersStatus ??
					(resultsStatus === 'current' || resultsStatus === 'running' ? 'current' : 'stale');
				const workflowRunning = opts.workflow?.status === 'running' || resultsStatus === 'running';
				const actions = workflowRunning
					? ['view_progress', 'cancel_workflow']
					: resultsStatus === 'failed'
						? ['inspect_failure', 'retry_workflow']
						: resultsStatus === 'current'
							? ['rerun_workflow']
							: resultsStatus === 'stale' || resultsStatus === 'incomplete'
								? ['update_workflow']
								: ['run_workflow'];
				return Promise.resolve({
					data: {
						schema_version: 1,
						project_id: 'p1',
						condition: resultsStatus,
						reason_codes: resultsReasonCodes,
						active_workflow_id: null,
						failed_phase_run_id: null,
						readiness: { configured: true, runnable: true, blockers: [] },
						phases: [],
						actions,
						prepared_layers: {
							status: artifactStatus(mapStatus),
							generation: m.version,
							reason_codes: [],
							items: m.layers
						},
						map_indicators: {
							status: artifactStatus(resultsStatus),
							reason_codes: resultsReasonCodes,
							items: descriptors.filter((item) => item.result_grain === 'grid_cell')
						},
						city_indicators: {
							status: artifactStatus(resultsStatus),
							reason_codes: resultsReasonCodes,
							items: descriptors.filter((item) => item.result_grain === 'region')
						},
						area_indicators: {
							status: artifactStatus(resultsStatus),
							reason_codes: resultsReasonCodes,
							items: descriptors.filter((item) => item.result_grain === 'custom_area')
						},
						reports: opts.reports ?? { status: 'absent', items: [] }
					},
					error: undefined
				});
			}
			if (path.endsWith('/layers')) {
				return opts.layersError
					? Promise.resolve({
							data: undefined,
							error: { detail: 'boom' },
							response: { status: 500 }
						})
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
						indicators: { ...comp(resultsStatus), affected: opts.indicatorsAffected ?? [] },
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
			if (path === '/api/v1/projects/{project_id}/workflow-runs') {
				return Promise.resolve({
					data: { items: opts.history ?? [] },
					error: undefined,
					response: { ok: true }
				});
			}
			// The per-run detail (task rows) is the same workflow with its tasks.
			if (path === '/api/v1/workflow-runs/{workflow_run_id}') {
				const id = init?.params?.path?.workflow_run_id ?? '';
				return Promise.resolve({
					data: opts.runDetails?.[id] ?? opts.workflow ?? null,
					error: undefined
				});
			}
			// The indicator catalog+status listing (NOT the /indicator-results values path).
			if (path.endsWith('/indicators')) {
				return Promise.resolve({
					data: { items: opts.indicators ?? [], ingested: true, network_mode: 'walking' },
					error: undefined
				});
			}
			// The project's published metrics the picker reads.
			if (path === '/api/v1/projects/{project_id}/metrics') {
				const families =
					opts.families ??
					(opts.indicators ?? []).map((it) => ({
						key: it.slug as string,
						label: it.name as string,
						summary: `What ${it.name} measures.`,
						unit_label: 'units',
						topic: 'access',
						topic_label: 'Access',
						grains: [
							{
								grain: it.result_grain as string,
								slug: it.slug as string,
								label: it.result_grain === 'region' ? 'Whole city' : 'Map grid',
								unit_label: 'units',
								basis_note:
									it.result_grain === 'region'
										? 'Averaged across the whole city, weighted by where people live.'
										: 'Averaged across the sample points inside each map square.'
							}
						]
					}));
				const items = families.map((family) => ({
					short_label: family.label
						.replace(/^Access to an? /, '')
						.replace(/^./, (c) => c.toUpperCase()),
					group: null,
					group_label: null,
					display: opts.hidden?.includes(family.key) ? 'hidden' : 'shown',
					default_display: 'shown',
					...family
				}));
				return Promise.resolve({ data: { items }, error: undefined });
			}
			if (path.endsWith('/area-summary')) {
				return Promise.resolve({ data: opts.areaSummary, error: undefined });
			}
			if (path.endsWith('/city-summary')) {
				return Promise.resolve({ data: { figures: opts.cityFigures ?? [] }, error: undefined });
			}

			// The /values columns transport is mocked at the module seam below, not here.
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
			if (path.endsWith('/access/{key}/view') && opts.accessView) {
				return Promise.resolve({
					data: opts.accessView(init?.params?.query ?? {}, init?.params?.path?.key ?? ''),
					response: { status: 200 },
					error: undefined
				});
			}
			if (path.includes('/geojson'))
				return Promise.resolve({ data: gridGeojson, error: undefined });
			if (path.includes('/region'))
				return Promise.resolve({ data: { bbox: [0, 0, 1, 1] }, error: undefined });
			return Promise.resolve({ data: undefined, error: undefined });
		}
	);

	// The bounded distribution, here simply the sorted values.
	const toSummary = (rsid: string, record: Record<string, number>) => {
		const item = opts.indicators?.find((i) => i.result_set_id === rsid);
		const region = opts.cityFigures?.find((i) => i.slug === item?.slug);
		const values = Float64Array.from(region ? [region.value] : Object.values(record)).sort();
		return {
			resultSetId: rsid,
			indicatorSlug: item?.slug ?? 'x',
			grain: item?.result_grain ?? 'grid_cell',
			count: values.length,
			finiteCount: values.length,
			values
		};
	};
	fetchSummary.mockImplementation((_projectId: string, rsid: string) => {
		const pending = opts.valuesPromiseByRsid?.[rsid];
		if (pending) return pending.then((record) => toSummary(rsid, record));
		return Promise.resolve(toSummary(rsid, opts.valuesByRsid?.[rsid] ?? opts.values ?? {}));
	});
}

/** A computed, numeric, grid_cell indicator for the picker. */
/** The raster a metric paints from, as the fake workspace names it. */
const painted = (slug: string) => expect.stringMatching(new RegExp(`^/r/${slug}/`));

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
	category: 'access',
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
	category: 'access',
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
	// Every topic open, as a reader who uses them all has left it: the folding is the
	// list's own test.
	saveOpenTopics(Object.values(TOPIC_KEYS));
	get.mockReset();
	apiFetch.mockReset();
	apiFetch.mockImplementation(() => Promise.resolve(Response.json({ tiles: [] })));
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
	replaceState.mockImplementation(setShallowUrl);
	// No intent by default — every test that wants one opts in.
	setUrl('/projects/p1/analysis');
	currentRun.panelOpen = false;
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
		custom_areas: undefined,
		region: {
			kind: 'place',
			query: 'Turin, Italy',
			country_code: 'IT',
			osm_type: 'relation',
			osm_id: 44880
		}
	};
	// A desktop window: the side panel and the top bar's chip. The phone has its
	// own test.
	return page.viewport(1280, 800);
});

// The "no project open → bounce to the selector" case is NOT tested here any more:
// the guard moved to routes/projects/[project_id]/+layout.svelte, which owns opening
// the project and renders its own dead-end state. A copy on this page could only
// re-assert the layout's behaviour, and the leftover copy it replaced was dead code —
// the layout never renders this page without a project.

/** The indicator list marks the mapped row: aria-pressed. */
const mapped = (row: { query(): Element | null }) =>
	row.query()?.getAttribute('aria-pressed') === 'true';
/** The run's status in the top bar (the harness stands in for the layouts). */
const topChip = (screen: Awaited<ReturnType<typeof render>>) => screen.getByTestId('top-bar-run');
const runPanel = (screen: Awaited<ReturnType<typeof render>>) => screen.getByTestId('run-panel');
/** The page itself, without the top bar. */
const pageArea = (screen: Awaited<ReturnType<typeof render>>) =>
	screen.getByTestId('analysis-page');

test('manifest error → shows a load-failure message, and Try again loads the page', async () => {
	wireGet(manifest({}), { layersError: true });
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/could not load the results/i)).toBeInTheDocument();
	const again = screen.getByRole('button', { name: 'Try again' }).element() as HTMLButtonElement;
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	// At once: the page also asks again by itself, and the button goes when that works.
	again.click();
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
});

test('a failed poll keeps the map and its results, and says it is reconnecting', async () => {
	// A deploy restarted the server mid-run: one poll answered 502, and the page
	// threw away a painted map for "Could not load the results."
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	// Retries off: `invalidateQueries` waits out every retry of the reads this mock
	// leaves unanswered, which is seconds of backoff and not the subject.
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(Harness, { client });
	await expect.element(screen.getByText('Population density').first()).toBeInTheDocument();
	const before = await screen.getByTestId('results-map').element();

	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 },
		layersError: true
	});
	await client.invalidateQueries();
	await expect.element(topChip(screen).getByText('Reconnecting…')).toBeInTheDocument();
	// The chip says it; the map carries no banner of its own.
	expect(pageArea(screen).getByText('Reconnecting…').query()).toBeNull();
	expect(screen.getByText(/could not load the results/i).query()).toBeNull();
	expect(await screen.getByTestId('results-map').element()).toBe(before);
	await expect.element(screen.getByText('Population density').first()).toBeInTheDocument();

	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	await client.invalidateQueries();
	await expect.element(screen.getByText('Reconnecting…')).not.toBeInTheDocument();
	expect(await screen.getByTestId('results-map').element()).toBe(before);
});

test('stale results remain inspectable and are marked out of date', async () => {
	// Staleness is metadata on a published generation, not absence. Keeping the
	// result visible lets a reader inspect it while the workflow offers an update.
	wireGet(manifest({ has_data: true, data_state: 'stale', layers: [gridLayer] }), {
		indicators: [densityItem],
		resultsStatus: 'stale',
		values: { c0: 1000, c1: 3000 }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', painted('population_per_sqkm'));
	// The chip says so.
	await expect.element(topChip(screen).getByText('Needs an update')).toBeInTheDocument();
	expect(goto).not.toHaveBeenCalled();
});

test('out-of-date results → the run summary says what the run would update', async () => {
	wireGet(manifest({ has_data: true, data_state: 'stale', layers: [gridLayer] }), {
		indicators: [densityItem],
		resultsStatus: 'stale',
		resultsReasonCodes: ['indicator_settings_changed'],
		indicatorsAffected: [
			{
				node: 'indicator:population_density',
				kind: 'indicator',
				status: 'will_update',
				reason_codes: ['indicator_settings_changed']
			}
		]
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect
		.element(topChip(screen).getByRole('button', { name: /update analysis/i }))
		.toBeInTheDocument();
	await topChip(screen)
		.getByRole('button', { name: /Details$/ })
		.click();
	const summary = runPanel(screen);
	await expect.element(summary.getByText('Updates: 1 indicator')).toBeInTheDocument();
	await expect.element(summary.getByText('Compute indicators')).toBeInTheDocument();
	await expect.element(summary.getByText('Out of date').first()).toBeInTheDocument();
});

test('incomplete setup → the chip blocks the run and links to the missing section', async () => {
	// Arriving here incomplete is a real path: a deep link, a bookmark, or the top
	// bar's run chip. The button used to be enabled and the request went out for
	// the backend to reject, with nothing on screen naming the gap.
	projectStore.config = { ...projectStore.config, region: { kind: 'place' } };
	wireGet(manifest({ has_data: false }), { indicators: [], resultsStatus: 'missing' });
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(topChip(screen).getByText('Setup incomplete')).toBeInTheDocument();
	await expect
		.element(topChip(screen).getByRole('link', { name: 'Finish setup' }))
		.toHaveAttribute('href', '/projects/p1/settings/study-area#boundary');
	expect(screen.getByRole('button', { name: /run analysis/i }).query()).toBeNull();
	// The chip says it once: no banner on the page.
	expect(pageArea(screen).getByText('Setup incomplete').query()).toBeNull();
});

test('nothing ever computed → an unpainted map, still no redirect', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [],
		resultsStatus: 'missing'
	});
	const screen = await render(Harness, { client: new QueryClient() });
	// No overlay text: the map keeps showing the study area and the chip states
	// what has run. The page must still not bounce the user elsewhere.
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-raster-url', '');
	expect(goto).not.toHaveBeenCalled();
});

test('a replacement compute keeps the published generation usable', async () => {
	// The workspace manifest reads only the atomic publication pointer. A private
	// replacement cannot leak partial per-slug results into this collection, so the
	// selector remains usable.
	wireGet(
		manifest({ has_data: true, data_state: 'current', compute_running: true, layers: [gridLayer] }),
		{ indicators: [densityItem], resultsStatus: 'running' }
	);
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	expect(screen.getByText(/computing indicators/i).query()).toBeNull();
	await expect
		.element(
			screen
				.getByTestId('indicators-panel')
				.getByRole('button', { name: 'Population density', exact: true })
		)
		.toBeEnabled();
	expect(goto).not.toHaveBeenCalled();
});

test('an indicator run keeps this run’s input layers and previews what is coming', async () => {
	// Data preparation has published; the indicator phase is computing in a worker.
	// The side panel lists the topics the scheduled steps will publish into, as
	// plain rows, with the run's one-line count.
	const task = (slug: string, status: string) => ({
		id: `t-${slug}`,
		task_key: slug,
		task_kind: 'indicator_compute',
		node_ref: slug,
		required: false,
		status,
		current_attempt_number: status === 'pending' ? 0 : 1
	});
	const metric = (key: string, topic: string, slug: string) => ({
		key,
		label: key,
		summary: `What ${key} measures.`,
		unit_label: 'units',
		topic: 'walkability',
		topic_label: topic,
		grains: [
			{ grain: 'grid_cell', slug, label: 'Map grid', unit_label: 'units', basis_note: 'Per cell.' }
		]
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [],
		resultsStatus: 'running',
		mapLayersStatus: 'current',
		families: [
			metric('Population density', 'Walkability', 'density_slug'),
			metric('Walkability index', 'Walkability', 'walk_slug'),
			metric('Transit access', 'Access', 'gtfs_slug')
		],
		workflow: {
			workflow_run_id: 'w1',
			status: 'running',
			scope: 'required',
			target_phase: 'indicator_computation',
			phases: [
				{
					id: 'p-prep',
					phase_key: 'data_preparation',
					position: 100,
					status: 'succeeded',
					steps_total: 9,
					steps_done: 9,
					warning_count: 0,
					freshness: 'current'
				},
				{
					id: 'p-ind',
					phase_key: 'indicator_computation',
					position: 200,
					status: 'running',
					steps_total: 32,
					steps_done: 14,
					warning_count: 0,
					freshness: 'stale',
					tasks: [task('density_slug', 'succeeded'), task('walk_slug', 'running')]
				}
			]
		}
	});
	const screen = await render(Harness, { client: new QueryClient() });

	const rail = screen.getByRole('complementary', { name: 'Indicators' });
	await expect.element(rail.getByText('Computing', { exact: true })).toBeVisible();
	expect(rail.getByText('14 of 32').query()).toBeNull();
	const coming = rail.getByRole('group', { name: 'Indicators being computed' });
	await expect.element(coming.getByText('Population density')).toBeVisible();
	await expect.element(coming.getByRole('heading', { name: 'Walkability' })).toBeVisible();
	// No transit metric is promised: no transit step is scheduled in this run.
	expect(coming.getByText('Transit access').query()).toBeNull();
	// Nothing in the preview can be opened yet, so nothing is a button.
	expect(coming.getByRole('button').elements()).toHaveLength(0);
});

test('indicators open as soon as the set publishes, while the phase still bakes tiles', async () => {
	// Every step has succeeded and the set is published; the phase runs on to bake
	// the map's tiles. "Computing 1 of 1" would hide what is already on the map.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		resultsStatus: 'running',
		mapLayersStatus: 'current',
		workflow: {
			workflow_run_id: 'w1',
			status: 'running',
			scope: 'required',
			target_phase: 'indicator_computation',
			phases: [
				{
					id: 'p-ind',
					phase_key: 'indicator_computation',
					position: 200,
					status: 'running',
					steps_total: 1,
					steps_done: 1,
					warning_count: 0,
					freshness: 'stale'
				}
			]
		}
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const panel = screen.getByTestId('indicators-panel');
	await expect
		.element(panel.getByRole('button', { name: 'Population density', exact: true }))
		.toBeVisible();
	expect(panel.getByText('Computing', { exact: true }).query()).toBeNull();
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
					steps_total: 1,
					steps_done: 0,
					warning_count: 0,
					freshness: 'stale'
				}
			]
		}
	});
	const screen = await render(Harness, { client: new QueryClient() });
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
	const screen = await render(Harness, { client: new QueryClient() });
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

test('a failed run → the chip says so and offers Run again; the map carries no banner', async () => {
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
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	await expect.element(topChip(screen).getByText("Last run didn't finish")).toBeInTheDocument();
	await expect
		.element(topChip(screen).getByRole('button', { name: 'Run again' }))
		.toBeInTheDocument();
	expect(screen.getByText('Analysis stopped').query()).toBeNull();
	expect(screen.getByText(/internal database detail/i).query()).toBeNull();
});

test('?panel=workflow opens the run panel beside the map, once', async () => {
	setUrl('/projects/p1/analysis?panel=workflow');
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(runPanel(screen)).toBeVisible();
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	const [url, opts] = goto.mock.calls.at(-1) as [URL, { replace?: boolean }];
	expect(new URL(url).searchParams.has('panel')).toBe(false);
	expect(opts.replace).toBe(true);
	await runPanel(screen).getByRole('button', { name: 'Close run details' }).click();
	expect(runPanel(screen).query()).toBeNull();
	await expect.element(topChip(screen).getByRole('button', { name: /Details$/ })).toHaveFocus();
});

test('the map element survives a run reaching a terminal state', async () => {
	// The whole point of the change: same DOM node before and after, so MapLibre is
	// never re-created and the camera, the curtain and the fit are never reset.
	wireGet(
		manifest({ has_data: true, data_state: 'current', compute_running: true, layers: [gridLayer] }),
		{ indicators: [densityItem], resultsStatus: 'running' }
	);
	// Retries off: `invalidateQueries` waits out every retry of the reads this mock
	// leaves unanswered, which is seconds of backoff and not the subject.
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(Harness, { client });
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

test('the first computed indicator is auto-selected', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	// No count default: the sole computed indicator is auto-selected on load.
	await expect
		.poll(() =>
			mapped(
				screen
					.getByTestId('indicators-panel')
					.getByRole('button', { name: 'Population density', exact: true })
			)
		)
		.toBe(true);
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', painted('population_per_sqkm'));
	await expect
		.element(screen.getByTestId('results-legend').getByText('Population density'))
		.toBeVisible();
});

// A project with two areas, read by density and by walkability, as the server sends
// them: density has a region twin (AREA_TWINS), whose copy it reads in, and the city
// figure; walkability, the measure the areas open on, has none, so its region_slug is
// null and it reads in the copy of the grid indicator the report maps it by. The
// population has no copy_slug: it is not offered. The families are the catalog's own:
// density at the grid and the region, walkability at the grid.
function wireAreas() {
	const areaItem = {
		...densityItem,
		slug: 'area_pop_per_sqkm',
		name: 'Population density per custom area',
		result_grain: 'custom_area',
		result_set_id: 'rs-area'
	};
	const walkabilityItem = {
		...densityItem,
		slug: 'area_pop_all_cities_walkability',
		name: 'Population-weighted walkability relative to 25 cities, per custom area',
		unit: 'z_score',
		result_grain: 'custom_area',
		result_set_id: 'rs-area-walkability',
		opens_areas: true
	};
	const area = (id: string, name: string, density: number, walkability: number) => ({
		type: 'Feature',
		id,
		geometry: null,
		properties: {
			name,
			area_pop_per_sqkm: density,
			area_pop_all_cities_walkability: walkability,
			area_population: 1000,
			analysed_share: 1
		}
	});
	const density = {
		key: 'population_density',
		label: 'Population density',
		summary: 'People per km² in each place itself, not its surroundings.',
		unit_label: 'people per km²',
		topic: 'walkability',
		topic_label: 'Walkability',
		grains: [
			{
				grain: 'grid_cell',
				slug: 'population_per_sqkm',
				label: 'Map grid',
				unit_label: 'people per km²',
				basis_note: ''
			},
			{
				grain: 'region',
				slug: 'pop_per_sqkm',
				label: 'Whole city',
				unit_label: 'people per km²',
				basis_note: ''
			}
		]
	};
	const walkability = {
		key: 'all_cities_walkability',
		label: 'Walkability relative to 25 cities',
		summary: '',
		unit_label: 'relative score',
		topic: 'walkability',
		topic_label: 'Walkability',
		grains: [
			{
				grain: 'grid_cell',
				slug: 'all_cities_walkability',
				label: 'Map grid',
				unit_label: 'relative score',
				basis_note: ''
			}
		]
	};
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [
			{ ...densityItem, distribution: { city_slug: 'pop_per_sqkm', target: null } },
			areaItem,
			walkabilityItem,
			{ ...densityItem, slug: 'pop_per_sqkm', result_grain: 'region', result_set_id: 'rs-city' }
		],
		families: [density, walkability],
		values: { c0: 1000, c1: 3000 },
		cityFigures: [{ slug: 'pop_per_sqkm', value: 5000 }],
		areaSummary: {
			type: 'FeatureCollection',
			file_overlaps: false,
			adds_up_to_region: true,
			shortfall: null,
			areas_population: 2000,
			region_population: 2000,
			indicators: [
				{
					slug: 'area_population',
					name: 'Population of each custom area',
					unit: 'people',
					copy_slug: null,
					region_slug: null
				},
				{
					slug: 'area_pop_per_sqkm',
					name: 'Population density per custom area',
					unit: 'people_per_km2',
					copy_slug: 'pop_per_sqkm',
					region_slug: 'pop_per_sqkm'
				},
				{
					slug: 'area_pop_all_cities_walkability',
					name: 'Population-weighted walkability relative to 25 cities, per custom area',
					unit: 'z_score',
					copy_slug: 'all_cities_walkability',
					region_slug: null
				}
			],
			features: [area('a', 'North', 8000, 0.4), area('b', 'South', 2000, -1.2)]
		}
	});
}

test('a measure moves the map to the areas, and a grid metric moves it back', async () => {
	withPeople();
	wireAreas();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-legend')).toBeVisible();
	await expect.poll(distribution).not.toBeNull();

	await screen.getByRole('button', { name: 'Custom areas' }).click();
	await screen.getByRole('combobox').selectOptions('Population density');

	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-visible', 'false');
	expect(distribution()).toBeNull();
	expect(screen.getByTestId('results-legend').query()).toBeNull();
	const legend = screen.getByTestId('areas-legend');
	await expect.element(legend.getByText('Population density')).toBeVisible();
	await expect.element(legend.getByText('Whole city:', { exact: false })).toBeVisible();
	await expect.element(screen.getByRole('rowheader', { name: 'North' })).toBeVisible();

	await screen.getByRole('button', { name: 'Indicators' }).click();
	await screen.getByRole('button', { name: 'Population density', exact: true }).click();

	await expect.element(map).toHaveAttribute('data-visible', 'true');
	await expect.element(screen.getByTestId('results-legend')).toBeVisible();
	expect(screen.getByTestId('areas-legend').query()).toBeNull();
});

test('a project reported by areas opens on them, read by walkability', async () => {
	projectStore.config = {
		...projectStore.config,
		custom_areas: { path: '/uploads/areas.gpkg', report_by_areas: true }
	};
	wireAreas();
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByTestId('areas-panel')).toBeVisible();
	await expect.element(screen.getByRole('combobox')).toHaveValue('area_pop_all_cities_walkability');
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-visible', 'false');
});

test("walkability by area reads in the catalog's words, with no whole-city line", async () => {
	projectStore.config = {
		...projectStore.config,
		custom_areas: { path: '/uploads/areas.gpkg', report_by_areas: true }
	};
	wireAreas();
	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByTestId('areas-panel')).toBeVisible();
	const legend = screen.getByTestId('areas-legend');
	await expect.element(legend.getByText('Walkability relative to 25 cities')).toBeVisible();
	await expect.element(screen.getByRole('columnheader', { name: 'relative score' })).toBeVisible();
	expect(legend.getByText('Whole city:', { exact: false }).query()).toBeNull();
	expect(screen.getByText('z_score').query()).toBeNull();
	expect(screen.getByRole('option', { name: 'Population of each custom area' }).query()).toBeNull();
});

test('a project reported by the grid opens on the indicators, with no area measure', async () => {
	projectStore.config = {
		...projectStore.config,
		custom_areas: { path: '/uploads/areas.gpkg', report_by_areas: false }
	};
	wireAreas();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-legend')).toBeVisible();

	await expect.element(screen.getByTestId('indicators-panel')).toBeVisible();
	expect(screen.getByTestId('areas-panel').query()).toBeNull();
	expect(screen.getByTestId('areas-legend').query()).toBeNull();
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-visible', 'true');
});

test('nothing is painted until the values arrive, then they are applied to the map', async () => {
	let resolveValues: (values: Record<string, number>) => void = () => {};
	const delayedValues = new Promise<Record<string, number>>((resolve) => {
		resolveValues = resolve;
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesPromiseByRsid: { 'rs-1': delayedValues }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	// The metric is auto-selected from the catalog while its values are still in
	// flight: the list marks it, the map has nothing to paint yet.
	await expect
		.poll(() =>
			mapped(
				screen
					.getByTestId('indicators-panel')
					.getByRole('button', { name: 'Population density', exact: true })
			)
		)
		.toBe(true);
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-raster-url', '');
	expect(screen.getByTestId('results-legend').query()).toBeNull();

	resolveValues({ c0: 1000, c1: 3000 });
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', painted('population_per_sqkm'));
});

test('a grid metric paints its value raster, fetching only its summary', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = await render(Harness, { client: new QueryClient() });

	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', '/r/population_per_sqkm/rs-1.json');
	expect(fetchSummary).toHaveBeenCalled();
	expect(screen.getByTestId('map-blocked').query()).toBeNull();
});

test('no raster_url shows map-blocked until the file is written', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [{ ...densityItem, raster_url: null }],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = await render(Harness, { client: new QueryClient() });

	// The legend is there (the values are), but nothing can paint yet.
	await expect.element(screen.getByTestId('results-legend')).toBeVisible();
	await expect
		.element(screen.getByRole('status').filter({ hasText: 'Not on the map yet' }))
		.toBeVisible();
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-raster-url', '');
});

test('switching metrics keeps the previous map frame (dimmed), then swaps atomically', async () => {
	// Two computed grid_cell metrics. Auto-selection follows the CATALOG's order (the
	// backend sorts by topic then label, and the page renders that order verbatim), so
	// the first listed metric is the one selected; it loads immediately, while the
	// switch TARGET is delayed so we can observe the switch window. Regression for:
	// during a switch the map must NOT blank and the legend must NOT collapse — the
	// previous frame stays (dimmed) until the new values arrive.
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
		indicators: [densityItem2, densityItem], // intersection density first ⇒ auto-selected
		valuesByRsid: { 'rs-2': { c0: 5, c1: 9 } }, // intersection density (auto-selected)
		valuesPromiseByRsid: { 'rs-1': delayedPop } // population density (switch target)
	});
	const screen = await render(Harness, { client: new QueryClient() });

	// The auto-selected metric loads and paints (nothing said over it).
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-metric-label', 'Intersection density');
	await expect.element(map).toHaveAttribute('data-waiting', '');

	// Switch to the other metric in the Indicators list.
	await screen
		.getByTestId('indicators-panel')
		.getByRole('button', { name: 'Population density', exact: true })
		.click();

	// Consistency: the map keeps painting the PREVIOUS metric (not blank), and says what it waits for.
	await expect.element(map).toHaveAttribute('data-metric-label', 'Intersection density');
	await expect.element(map).toHaveAttribute('data-waiting', 'Loading Population density…');
	await expect.element(map).toHaveAttribute('data-raster-url', painted('intersection_density'));

	// The values are in, but not the tiles: they load behind the visible frame.
	resolvePop({ c0: 1, c1: 2 });
	await expect.element(map).toHaveAttribute('data-staged-url', painted('population_per_sqkm'));
	await expect.element(map).toHaveAttribute('data-metric-label', 'Intersection density');
	await expect.element(map).toHaveAttribute('data-waiting', 'Loading Population density…');

	// Atomic swap once they are in: map flips to the new metric, and the message goes.
	await screen.getByRole('button', { name: 'staged tiles loaded' }).click();
	await expect.element(map).toHaveAttribute('data-staged-url', '');
	await expect.element(map).toHaveAttribute('data-metric-label', 'Population density');
	await expect.element(map).toHaveAttribute('data-waiting', '');
});

test('the next metric waits on its own scale while the first keeps its colours', async () => {
	const walkability: ListItem = {
		...densityItem,
		slug: 'all_cities_walkability',
		name: 'Walkability',
		category: 'walkability',
		result_set_id: 'rs-2'
	};
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		// The fake catalogue puts both under access; walkability has a scale of its own.
		indicators: [densityItem, walkability],
		valuesByRsid: { 'rs-1': { c0: 1, c1: 2, c2: 3, c3: 4, c4: 5 }, 'rs-2': { c0: 1, c1: 2 } }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	const access = scaleColours('access', 5).join();
	await expect.element(map).toHaveAttribute('data-colors', access);

	await screen
		.getByTestId('indicators-panel')
		.getByRole('button', { name: 'Walkability', exact: true })
		.click();
	await expect
		.element(map)
		.toHaveAttribute('data-staged-colors', scaleColours('midpoint', 5).join());
	await expect.element(map).toHaveAttribute('data-staged-ends', '-6 6');
	await expect.element(map).toHaveAttribute('data-colors', access);
});

/** Population density's distribution cannot be read; every other metric's can. */
function rejectPopulationSummary(error: Error = new Error('unreadable')) {
	const answer = fetchSummary.getMockImplementation()!;
	fetchSummary.mockImplementation((projectId: string, rsid: string, ...rest: unknown[]) =>
		rsid === 'rs-1' ? Promise.reject(error) : answer(projectId, rsid, ...rest)
	);
}

const summaryFailed = (client: QueryClient) =>
	client.getQueryCache().findAll({
		queryKey: ['result-summary'],
		predicate: (query) => query.state.status === 'error'
	}).length > 0;

test('an indicator whose distribution cannot be read says so, and the map stops loading', async () => {
	const intersections: ListItem = {
		...densityItem,
		slug: 'intersection_density',
		name: 'Intersection density',
		result_set_id: 'rs-2'
	};
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [intersections, densityItem],
		valuesByRsid: { 'rs-2': { c0: 5, c1: 9 }, 'rs-1': { c0: 1, c1: 2 } }
	});
	rejectPopulationSummary();
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(Harness, { client });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-raster-url', painted('intersection_density'));

	const panel = screen.getByTestId('indicators-panel');
	await panel.getByRole('button', { name: 'Population density', exact: true }).click();

	// Nothing more is coming, so nothing says it is, and the map does not go on
	// showing the previous metric under the one the reader chose.
	await expect.element(screen.getByTestId('map-failed')).toBeVisible();
	await expect.element(map).toHaveAttribute('data-waiting', '');
	await expect.element(map).toHaveAttribute('data-raster-url', '');
	await expect.element(screen.getByText('Loading…')).not.toBeInTheDocument();
	await expect.element(screen.getByTestId('results-legend')).not.toBeInTheDocument();

	await panel.getByRole('button', { name: 'Intersection density', exact: true }).click();
	await expect.element(map).toHaveAttribute('data-raster-url', painted('intersection_density'));
	await expect.element(screen.getByTestId('map-failed')).not.toBeInTheDocument();
});

test('a summary a run is holding back is waiting, not a failed indicator', async () => {
	// A run that owns the project database answers every read 409. New values are
	// on their way, so there is nothing to report.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		resultsStatus: 'running'
	});
	rejectPopulationSummary(new ApiProblemError({ code: 'pipeline_running' }, 409));
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(Harness, { client });

	await expect.poll(() => summaryFailed(client)).toBe(true);
	await tick();
	await expect.element(screen.getByTestId('map-failed')).not.toBeInTheDocument();
});

test('with the indicator list unread, the map says so, and Try again reads it', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1, c1: 2 }
	});
	const answer = get.getMockImplementation()!;
	let unread = true;
	get.mockImplementation((path: string, init?: unknown) =>
		unread && path.endsWith('/metrics')
			? Promise.reject(new TypeError('Failed to fetch'))
			: answer(path, init)
	);
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(Harness, { client });
	const alert = screen.getByTestId('map-failed');
	await expect.element(alert).toMatchTextContent(/Could not load the indicator list/);

	unread = false;
	await alert.getByRole('button', { name: 'Try again' }).click();
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', painted(densityItem.slug as string));
	await expect.element(alert).not.toBeInTheDocument();
});

test('a map chosen while the server is away paints by itself once it is back', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1, c1: 2 }
	});
	let away = true;
	apiFetch.mockImplementation(() =>
		away
			? Promise.reject(new TypeError('Failed to fetch'))
			: Promise.resolve(Response.json({ tiles: [] }))
	);
	const screen = await render(Harness, { client: createAppQueryClient() });
	const alert = screen.getByTestId('map-failed');
	await expect.element(alert).toBeVisible();
	away = false;
	await expect.element(alert).not.toBeInTheDocument();
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', painted(densityItem.slug as string));
});

test('a raster the map cannot read says so, and Try again reads it', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1, c1: 2 }
	});
	apiFetch.mockImplementation(() => Promise.resolve(new Response('', { status: 502 })));
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(Harness, { client });
	const alert = screen.getByTestId('map-failed');
	await expect.element(alert).toMatchTextContent(/Could not load this indicator/);

	// Trying again and failing again does not take the message away meanwhile.
	let answerNow = (_: Response) => {};
	apiFetch.mockImplementation(() => new Promise((resolve) => (answerNow = resolve)));
	await alert.getByRole('button', { name: 'Try again' }).click();
	await expect.poll(() => apiFetch.mock.calls.length).toBeGreaterThan(1);
	await tick();
	await expect.element(alert).toBeVisible();
	answerNow(Response.json({ tiles: [] }));
	await expect.element(alert).not.toBeInTheDocument();
});

test.each([
	['Run', 'Update analysis', { running: false }, '/workflow-runs', 'Could not start the analysis.'],
	['Cancel', 'Cancel', { running: true }, '/cancel', 'Could not cancel']
])(
	'%s without an answer says so, and the button works again',
	async (_, name, { running }, path, said) => {
		wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
			indicators: [densityItem],
			values: { c0: 1, c1: 2 },
			...(running ? { workflow: indicatorRunState('w1', 'running') } : { resultsStatus: 'stale' })
		});
		const answer = post.getMockImplementation()!;
		post.mockImplementation((url: string, init?: unknown) =>
			url.endsWith(path) ? Promise.reject(new TypeError('Failed to fetch')) : answer(url, init)
		);
		const error = vi.spyOn(toast, 'error');
		onTestFinished(() => error.mockRestore());
		const screen = await render(Harness, { client: new QueryClient() });
		const button = topChip(screen).getByRole('button', { name, exact: true });
		await button.click();
		await expect.poll(() => error.mock.calls[0]?.[0]).toMatch(said);
		await expect.element(button).toBeEnabled();
	}
);

test('a summary a run held back is read again by itself', async () => {
	// A set the run took from cache keeps its id, so no new key would ask again.
	const published = { indicators: [densityItem], values: { c0: 1, c1: 2 } };
	const opened = manifest({ has_data: true, data_state: 'current', layers: [gridLayer] });
	wireGet(opened, { ...published, resultsStatus: 'running' });
	rejectPopulationSummary(new ApiProblemError({ code: 'pipeline_running' }, 409));
	const client = createAppQueryClient();
	const screen = await render(Harness, { client });
	await expect.poll(() => summaryFailed(client)).toBe(true);

	wireGet(opened, published);
	await client.invalidateQueries({ queryKey: ['project-workspace'] });

	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', painted(densityItem.slug as string));
	await expect.element(screen.getByTestId('map-failed')).not.toBeInTheDocument();
});

test('a metric published at two grains is one entry, and the map paints the grid one', async () => {
	// "Access to fresh food market" is published as a map surface (grid) AND a city
	// figure (region). One picker entry, under its plain-language label — not two rows
	// named after the slugs behind them. The map paints the grid member; the region
	// member is a whole-city figure, not a competing map option.
	const gridAccess: ListItem = {
		...densityItem,
		slug: 'pct_access_500m_fresh_food_market_score',
		name: 'Population-share with sample-point access to fresh food market',
		category: 'access',
		result_grain: 'grid_cell',
		result_set_id: 'rs-grid'
	};
	const regionAccess: ListItem = {
		...densityItem,
		slug: 'pop_pct_access_500m_fresh_food_market_score',
		name: 'Population-weighted regional access to fresh food market',
		category: 'access',
		result_grain: 'region',
		result_set_id: 'rs-region'
	};
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [gridAccess, regionAccess],
		families: [
			{
				key: 'sp_access_fresh_food_market_score',
				label: 'Access to a fresh food market',
				summary: 'People living within a 500 m walk of a fresh food market.',
				unit_label: '% with access',
				topic: 'access',
				topic_label: 'Access',
				grains: [
					{
						grain: 'grid_cell',
						slug: 'pct_access_500m_fresh_food_market_score',
						label: 'Map grid',
						unit_label: 'access score (0–100)',
						basis_note: 'Averaged across the sample points inside each map square.'
					},
					{
						grain: 'region',
						slug: 'pop_pct_access_500m_fresh_food_market_score',
						label: 'Whole city',
						unit_label: '% with access',
						basis_note: 'Averaged across the whole city, weighted by where people live.'
					}
				]
			}
		],
		valuesByRsid: { 'rs-grid': { c0: 10, c1: 20 }, 'rs-region': { r0: 62 } }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');

	// One picker entry, carrying the editorial label rather than either slug's name.
	await expect.element(map).toHaveAttribute('data-metric-label', 'Access to a fresh food market');
	await expect
		.element(map)
		.toHaveAttribute('data-raster-url', painted('pct_access_500m_fresh_food_market_score'));

	// Grain is implementation/configuration detail in this compact workspace; no
	// second selector competes with the indicator picker.
	expect(screen.getByRole('button', { name: 'Whole city' }).query()).toBeNull();
});

test('a recompute repoints the selected metric at the new result_set (no reload needed)', async () => {
	// Regression: after an indicator recompute the SAME slug gets a NEW result_set
	// id; the page must follow it (the values endpoint is keyed by id) instead of
	// painting the stale result set until a manual reload.
	const client = new QueryClient();
	const allValues = { 'rs-1': { c0: 1000, c1: 3000 }, 'rs-2': { c0: 5, c1: 7 } };
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem], // rs-1
		valuesByRsid: allValues
	});
	const screen = await render(Harness, { client });
	const legend = screen.getByTestId('results-legend');
	// The top value is a class of its own, so the range above it ends in the same label.
	await expect.element(legend.getByText('3k', { exact: true }).first()).toBeVisible();

	// Recompute: same slug, NEW result_set id. Re-wire the manifest + invalidate it
	// (the app-shell completion bridge does this invalidation in production).
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [{ ...densityItem, result_set_id: 'rs-2' }],
		valuesByRsid: allValues
	});
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });

	// The page repoints to the new generation automatically — no manual reload: the
	// legend's range is the new result set's (5–7), not the old one's (1k–3k).
	await expect.element(legend.getByText('7', { exact: true }).first()).toBeVisible();
});

test('a hidden first metric is not the one Analysis opens on', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [
			densityItem,
			{ ...densityItem, slug: 'walkability', name: 'Walkability', result_set_id: 'rs-w' }
		],
		hidden: ['population_per_sqkm']
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', painted('walkability'));
});

test('with every metric hidden, Analysis paints none of them', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		hidden: ['population_per_sqkm']
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('No indicators are shown.').first()).toBeInTheDocument();
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-raster-url', '');
});

const twoMetrics = (hidden?: string[]) =>
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [
			densityItem,
			{ ...densityItem, slug: 'walkability', name: 'Walkability', result_set_id: 'rs-w' }
		],
		hidden
	});

test('?metric= opens Analysis on that metric, hidden ones included', async () => {
	twoMetrics(['population_per_sqkm']);
	setUrl('/projects/p1/analysis?metric=population_per_sqkm');
	const screen = await render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', painted('population_per_sqkm'));
});

test('an unknown ?metric= falls back to the normal default', async () => {
	twoMetrics(['population_per_sqkm']);
	setUrl('/projects/p1/analysis?metric=nope');
	const screen = await render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', painted('walkability'));
});

test('?layer= opens Analysis on that input layer, and a pick brings the indicators back', async () => {
	const lst = {
		...gridLayer,
		id: 'heat_lst',
		name: 'Land surface temperature',
		theme: 'urban_heat',
		surface: true
	};
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer, lst] }), {
		indicators: [densityItem]
	});
	setUrl('/projects/p1/analysis?layer=heat_lst');
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-visible', 'false');
	await expect
		.element(screen.getByRole('dialog').getByRole('checkbox', { name: /Land surface temperature/ }))
		.toBeChecked();
	await screen
		.getByTestId('indicators-panel')
		.getByRole('button', { name: 'Population density', exact: true })
		.click();
	await expect.element(map).toHaveAttribute('data-visible', 'true');
});

test('a pick made after ?metric= sticks, and a later link to another metric still applies', async () => {
	twoMetrics();
	setUrl('/projects/p1/analysis?metric=walkability');
	const client = new QueryClient();
	const screen = await render(Harness, { client });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-raster-url', painted('walkability'));
	await screen
		.getByTestId('indicators-panel')
		.getByRole('button', { name: 'Population density', exact: true })
		.click();
	await expect.element(map).toHaveAttribute('data-raster-url', painted('population_per_sqkm'));
	// A metrics refetch must not re-apply the link.
	await client.invalidateQueries();
	await expect.element(map).toHaveAttribute('data-raster-url', painted('population_per_sqkm'));
	// A client-side navigation to a link is a new request, even to the same metric.
	setUrl('/projects/p1/analysis');
	await new Promise((resolve) => setTimeout(resolve, 0));
	setUrl('/projects/p1/analysis?metric=walkability');
	await expect.element(map).toHaveAttribute('data-raster-url', painted('walkability'));
});

test('a full re-run repaints the indicator the reader chose, not the first one', async () => {
	// Data preparation withdraws every metric while it re-publishes; they come back
	// under new result_set ids. The pick is the reader's and outlives the gap.
	const client = new QueryClient();
	const walkItem = {
		...densityItem,
		slug: 'walkability',
		name: 'Walkability',
		result_set_id: 'rs-w'
	};
	const published = (density: string, walk: string) =>
		wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
			indicators: [
				{ ...densityItem, result_set_id: density },
				{ ...walkItem, result_set_id: walk }
			]
		});
	published('rs-1', 'rs-w');
	const screen = await render(Harness, { client });
	const panel = screen.getByTestId('indicators-panel');
	await expect
		.poll(() => mapped(panel.getByRole('button', { name: 'Population density', exact: true })))
		.toBe(true);
	await panel.getByRole('button', { name: 'Walkability', exact: true }).click();
	await expect
		.poll(() => mapped(panel.getByRole('button', { name: 'Walkability', exact: true })))
		.toBe(true);

	wireGet(manifest({ has_data: true, data_state: 'running', layers: [gridLayer] }), {
		indicators: [],
		resultsStatus: 'stale',
		mapLayersStatus: 'running'
	});
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });
	await expect
		.element(panel.getByRole('button', { name: 'Walkability', exact: true }))
		.not.toBeInTheDocument();

	published('rs-2', 'rs-w2');
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });
	await expect
		.poll(() =>
			mapped(
				screen
					.getByTestId('indicators-panel')
					.getByRole('button', { name: 'Walkability', exact: true })
			)
		)
		.toBe(true);
});

test('the side panel takes the focus with it, there and back', async () => {
	wireAreas();
	const screen = await render(Harness, { client: new QueryClient() });
	const back = screen.getByRole('button', { name: 'Indicators' });
	for (const name of ['Custom areas', 'Downloads']) {
		await screen.getByRole('button', { name }).click();
		await expect.element(back).toHaveFocus();
		await back.click();
		await expect.element(screen.getByRole('button', { name })).toHaveFocus();
	}
});

test('a run that ends leaves the panel the reader is in', async () => {
	const client = new QueryClient();
	const run = (status: string) => ({
		workflow_run_id: 'w1',
		status,
		scope: 'required',
		target_phase: 'indicator_computation',
		phases: [runPhase('indicator_computation', 200, status)]
	});
	const m = manifest({ has_data: true, data_state: 'current', layers: [gridLayer] });
	wireGet(m, {
		indicators: [{ ...densityItem, computed: false, result_set_id: null }],
		resultsStatus: 'running',
		workflow: run('running')
	});
	const screen = await render(Harness, { client });
	const back = screen
		.getByRole('complementary', { name: 'Indicators' })
		.getByRole('button', { name: 'Indicators' });
	await screen.getByRole('button', { name: 'Downloads' }).click();
	await expect.element(back).toHaveFocus();

	wireGet(m, { indicators: [densityItem], workflow: run('succeeded') });
	await client.invalidateQueries({ queryKey: ['project-workflow-state', 'p1'] });
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });
	await expect.element(screen.getByTestId('results-legend')).toBeVisible();
	expect(screen.getByTestId('indicators-panel').query()).toBeNull();
	await expect.element(back).toHaveFocus();
});

test('a run that computed indicators ends on the indicator list', async () => {
	// The reader looked at the downloads while the indicators computed. When they
	// publish, the side panel turns to them: they are what the run was for.
	const client = new QueryClient();
	const phases = (indicatorStatus: string) => [
		{
			id: 'p-prep',
			phase_key: 'data_preparation',
			position: 100,
			status: 'succeeded',
			steps_total: 9,
			steps_done: 9,
			warning_count: 0,
			freshness: 'current'
		},
		{
			id: 'p-ind',
			phase_key: 'indicator_computation',
			position: 200,
			status: indicatorStatus,
			steps_total: 1,
			steps_done: indicatorStatus === 'running' ? 0 : 1,
			warning_count: 0,
			freshness: indicatorStatus === 'running' ? 'stale' : 'current'
		}
	];
	const workflow = (status: string, indicatorStatus: string) => ({
		workflow_run_id: 'w1',
		status,
		scope: 'required',
		target_phase: 'indicator_computation',
		phases: phases(indicatorStatus)
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		// In the catalog, not yet published.
		indicators: [{ ...densityItem, computed: false, result_set_id: null }],
		resultsStatus: 'running',
		mapLayersStatus: 'current',
		workflow: workflow('running', 'running')
	});
	const screen = await render(Harness, { client });
	await screen.getByRole('button', { name: 'Downloads' }).click();
	expect(screen.getByTestId('indicators-panel').query()).toBeNull();
	// Back to the map: the panel is not turned under a reader's focus.
	(document.activeElement as HTMLElement).blur();

	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		workflow: workflow('succeeded', 'succeeded')
	});
	await client.invalidateQueries({ queryKey: ['project-workflow-state', 'p1'] });
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });
	await expect.element(screen.getByTestId('indicators-panel')).toBeVisible();
});

test('while data preparation runs, Indicators stays and the report waits for the run', async () => {
	// A full re-run withdraws the published indicators and input layers. The side
	// panel keeps the indicators, saying what comes next, and the out-of-date report
	// offers no update the server would refuse: this run makes a new one.
	const phase = (phase_key: string, position: number, status: string) => ({
		id: `p-${phase_key}`,
		phase_key,
		position,
		status,
		steps_total: 0,
		steps_done: 0,
		warning_count: 0,
		freshness: 'stale'
	});
	wireGet(manifest({ has_data: true, data_state: 'running', layers: [gridLayer] }), {
		indicators: [],
		resultsStatus: 'stale',
		mapLayersStatus: 'running',
		reports: {
			status: 'stale',
			items: [
				{
					report_id: 'run-en',
					name: 'Spatial indicators for healthy and sustainable cities',
					language: 'en',
					format: 'pdf',
					download_url: '/api/v1/projects/p1/reports/run-en',
					completed_at: '2026-10-10T12:00:00Z'
				}
			]
		},
		workflow: {
			workflow_run_id: 'w1',
			status: 'running',
			scope: 'required',
			target_phase: 'report_generation',
			phases: [
				phase('data_preparation', 100, 'running'),
				phase('indicator_computation', 200, 'blocked'),
				phase('report_generation', 300, 'blocked')
			]
		}
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const rail = screen.getByRole('complementary', { name: 'Indicators' });
	await expect.element(rail.getByText('Preparing data')).toBeVisible();

	await rail.getByRole('button', { name: 'Downloads' }).click();
	await expect.element(rail.getByText('This run will update it.')).toBeVisible();
	expect(rail.getByRole('button', { name: /report/i }).query()).toBeNull();
});

const runPhase = (phase_key: string, position: number, status: string) => ({
	id: `p-${phase_key}`,
	phase_key,
	position,
	status,
	steps_total: status === 'succeeded' ? 1 : 0,
	steps_done: status === 'succeeded' ? 1 : 0,
	warning_count: 0,
	freshness: status === 'succeeded' ? 'current' : 'stale'
});

test('an indicator-only recompute keeps a reused grid visible and labels it until settled', async () => {
	// The workspace still lists the same usable grid during the worker run.
	const client = new QueryClient();
	const wire = (resultsStatus: string) =>
		wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
			indicators: [densityItem],
			resultsStatus,
			mapLayersStatus: 'current',
			values: { c0: 1000, c1: 3000 }
		});
	wire('current');
	const screen = await render(Harness, { client });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-raster-url', painted('population_per_sqkm'));

	wire('running');
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });
	const updating = screen.getByText(/Showing previous results/);
	await expect.element(updating).toBeVisible();
	await expect.element(map).toHaveAttribute('data-raster-url', painted('population_per_sqkm'));

	wire('current');
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });
	await expect.element(updating).not.toBeInTheDocument();
	await expect.element(map).toHaveAttribute('data-raster-url', painted('population_per_sqkm'));
});

test('a full re-run never paints the sets it replaces when they come back mid-run', async () => {
	// Data preparation withdraws every set while it reports the results as updating.
	// The indicator phase then reads the previous generation again, under the same
	// ids, until it publishes. Those ids are the ones being replaced: no paint.
	const client = new QueryClient();
	const wire = (resultsStatus: string, mapLayersStatus: string, indicators: ListItem[]) =>
		wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
			indicators,
			resultsStatus,
			mapLayersStatus,
			values: { c0: 1000, c1: 3000 }
		});
	wire('current', 'current', [densityItem]);
	const screen = await render(Harness, { client });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-raster-url', painted('population_per_sqkm'));

	wire('running', 'running', []);
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });
	await expect.element(map).toHaveAttribute('data-raster-url', '');

	wire('running', 'current', [densityItem]);
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });
	await expect
		.element(
			screen
				.getByTestId('indicators-panel')
				.getByRole('button', { name: 'Population density', exact: true })
		)
		.toBeInTheDocument();
	await new Promise((resolve) => setTimeout(resolve, 300));
	expect(map.element().getAttribute('data-raster-url')).toBe('');

	wire('current', 'current', [{ ...densityItem, result_set_id: 'rs-2' }]);
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });
	await expect.element(map).toHaveAttribute('data-raster-url', painted('population_per_sqkm'));
});

test('a run whose indicators come from cache still ends on the indicator list', async () => {
	// Reused results take the indicator phase from queued to done between two polls:
	// the page never sees it computing. The run queued them, so it ends on them.
	const client = new QueryClient();
	const wire = (phases: ReturnType<typeof runPhase>[], status: string) =>
		wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
			indicators: [densityItem],
			mapLayersStatus: 'current',
			workflow: {
				workflow_run_id: 'w1',
				status,
				scope: 'required',
				target_phase: 'report_generation',
				phases
			}
		});
	wire(
		[
			runPhase('data_preparation', 100, 'succeeded'),
			runPhase('indicator_computation', 200, 'ready'),
			runPhase('report_generation', 300, 'blocked')
		],
		'running'
	);
	const screen = await render(Harness, { client });
	await screen.getByRole('button', { name: 'Downloads' }).click();
	expect(screen.getByTestId('indicators-panel').query()).toBeNull();
	(document.activeElement as HTMLElement).blur();

	wire(
		[
			runPhase('data_preparation', 100, 'succeeded'),
			runPhase('indicator_computation', 200, 'succeeded'),
			runPhase('report_generation', 300, 'succeeded')
		],
		'succeeded'
	);
	await client.invalidateQueries({ queryKey: ['project-workflow-state', 'p1'] });
	await expect.element(screen.getByTestId('indicators-panel')).toBeVisible();
});

test('a report the run is already making says so, before the workspace catches up', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		mapLayersStatus: 'current',
		reports: {
			status: 'stale',
			items: [
				{
					report_id: 'run-en',
					name: 'Spatial indicators for healthy and sustainable cities',
					language: 'en',
					format: 'pdf',
					download_url: '/api/v1/projects/p1/reports/run-en',
					completed_at: '2026-10-10T12:00:00Z'
				}
			]
		},
		workflow: {
			workflow_run_id: 'w1',
			status: 'running',
			scope: 'required',
			target_phase: 'report_generation',
			phases: [
				runPhase('indicator_computation', 200, 'succeeded'),
				runPhase('report_generation', 300, 'running')
			]
		}
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await screen.getByRole('button', { name: 'Downloads' }).click();
	const rail = screen.getByRole('complementary', { name: 'Indicators' });
	await expect.element(rail.getByText('Being made…')).toBeVisible();
	expect(rail.getByText(/Out of date/).query()).toBeNull();
});

test('a sample-point-only metric is not offered at all', async () => {
	// Replaces "a sample_point metric defaults the distribution chart to violin".
	// Sample-point results are compute intermediates — the reference tool publishes at
	// city and grid scale only — so they are not portal objects and the per-grain chart
	// default they used to drive is unreachable. The page stays put rather than
	// offering a metric it cannot paint.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [samplePointItem],
		valuesByRsid: { 'rs-sp': { c0: 100, c1: 250, c2: 600 } }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-raster-url', '');
	expect(goto).not.toHaveBeenCalled();
});

test('a whole-city-only result is not offered on the map', async () => {
	// A region figure has nothing to paint, so it is not an indicator here: no list,
	// no legend. The input layers are still there to read and download.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [cityItem],
		valuesByRsid: { 'rs-city': { r0: 74 } }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-raster-url', '');
	await expect.element(screen.getByRole('button', { name: 'Input layers' })).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: 'Downloads' })).toBeInTheDocument();
	expect(screen.getByTestId('indicators-panel').getByRole('listitem').query()).toBeNull();
	expect(screen.getByText(/Nothing matches/).query()).toBeNull();
	expect(screen.getByTestId('results-legend').query()).toBeNull();
	expect(goto).not.toHaveBeenCalled();
});

test('the indicator surface can be hidden without clearing the selection', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = await render(Harness, { client: new QueryClient() });

	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-visible', 'true');

	// The eye lives on the legend, and the legend stays when the surface is hidden:
	// it is how the surface comes back.
	const legend = screen.getByTestId('results-legend');
	await legend.getByRole('button', { name: 'Hide indicator layer' }).click();
	await expect.element(map).toHaveAttribute('data-visible', 'false');
	await expect.element(legend.getByText('Population density')).toBeVisible();
	await expect
		.poll(() =>
			mapped(
				screen
					.getByTestId('indicators-panel')
					.getByRole('button', { name: 'Population density', exact: true })
			)
		)
		.toBe(true);

	await legend.getByRole('button', { name: 'Show indicator layer' }).click();
	await expect.element(map).toHaveAttribute('data-visible', 'true');
});

test('the legend explains the painted indicator on demand', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	expect(screen.getByText('What Population density measures.').query()).toBeNull();

	await screen.getByRole('button', { name: 'About Population density' }).click();
	await expect.element(screen.getByText('What Population density measures.')).toBeVisible();
	await expect
		.element(screen.getByText('Averaged across the sample points inside each map square.'))
		.toBeVisible();
});

test('the run summary keeps data preparation visible after indicators are recomputed', async () => {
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
					steps_total: 1,
					steps_done: 1,
					warning_count: 0,
					error: null,
					freshness: 'current'
				}
			]
		}
	});

	const screen = await render(Harness, { client: new QueryClient() });
	await topChip(screen)
		.getByRole('button', { name: /Details$/ })
		.click();
	const timeline = runPanel(screen);
	await expect.element(timeline.getByText('Prepare data')).toBeInTheDocument();
	await expect.element(timeline.getByText('Compute indicators')).toBeInTheDocument();
	await expect.element(timeline.getByText('Generate report')).toBeInTheDocument();
});

test('running data preparation alone does not auto-run descendants', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } }
	});
	const screen = await render(Harness, { client: new QueryClient() });

	await topChip(screen)
		.getByRole('button', { name: /Details$/ })
		.click();
	await runPanel(screen)
		.getByRole('button', { name: /run data preparation/i })
		.click();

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
	// Offered once a run has ended.
	const ended = (phase: ReturnType<typeof runPhase>) => ({
		...phase,
		started_at: '2026-12-18T10:00:00Z',
		completed_at: '2026-12-18T10:05:00Z'
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 } },
		workflow: {
			workflow_run_id: 'w1',
			status: 'succeeded',
			scope: 'required',
			target_phase: 'report_generation',
			phases: [
				ended(runPhase('data_preparation', 100, 'succeeded')),
				ended(runPhase('indicator_computation', 200, 'succeeded')),
				ended(runPhase('report_generation', 300, 'succeeded'))
			]
		}
	});
	const screen = await render(Harness, { client: new QueryClient() });

	await topChip(screen)
		.getByRole('button', { name: /Details$/ })
		.click();
	await runPanel(screen).getByRole('button', { name: 'Get newer data and update' }).click();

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
	const screen = await render(Harness, { client: new QueryClient() });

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
	const screen = await render(Harness, { client: new QueryClient() });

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

	const screen = await render(Harness, { client: new QueryClient() });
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

test('arriving with the run intent starts the workflow once — no second click', async () => {
	setUrl('/projects/p1/analysis?autorun=1');
	wireGet(manifest({}), { resultsStatus: 'missing' });

	const screen = await render(Harness, { client: new QueryClient() });

	await expect.poll(() => runCalls().length).toBe(1);
	// The intent is spent on arrival: the address it leaves behind carries no
	// `autorun`, and it replaces its history entry, so neither a reload nor Back
	// can fire the run a second time.
	const [url, opts] = goto.mock.calls.at(-1) as [URL, { reset?: boolean; replace?: boolean }];
	expect(new URL(url).searchParams.has('autorun')).toBe(false);
	expect(opts.replace).toBe(true);
	// Nor does it move the reader: scroll and focus stay where they were.
	expect(opts.reset).toBe(false);

	// Spent once, however many times the effect re-runs: it reads the analysis
	// state, the workflow state and the address, which all change as a run starts.
	// That is why the sentinel is a plain `let` and not `$state`.
	await new Promise((resolve) => setTimeout(resolve, 400));
	expect(runCalls().length).toBe(1);
	expect(screen.getByText('Setup incomplete').query()).toBeNull();
});

test('arriving to update the report runs the report step alone', async () => {
	setUrl('/projects/p1/analysis?autorun=report');
	wireGet(manifest({ has_data: true, layers: [gridLayer] }), { indicators: [densityItem] });

	await render(Harness, { client: new QueryClient() });

	await expect.poll(() => runCalls().length).toBe(1);
	expect(runCalls()[0][1].body).toMatchObject({
		scope: 'phase_only',
		start_phase: 'report_generation',
		target_phase: 'report_generation'
	});
	const [url] = goto.mock.calls.at(-1) as [URL];
	expect(new URL(url).searchParams.has('autorun')).toBe(false);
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

	await render(Harness, { client: new QueryClient() });

	await expect.poll(() => runCalls().length).toBe(1);
	expect(runCalls()[0][1].body.start_phase).toBe('indicator_computation');
	expect(runCalls()[0][1].body.recompute_policy).toBe('always');
});

test('the intent waits for the workspace, whose actions decide whether a run can start', async () => {
	// The order the Overview's CTA produces. The Overview already holds the analysis
	// state and the workflow state in the shared cache, so both gates pass on the
	// first frame here while the workspace, which that page never fetches, is still
	// loading. Deciding then read "no run action offered" and spent the intent without
	// starting anything, so the user had to click Run a second time.
	setUrl('/projects/p1/analysis?autorun=1');
	wireGet(manifest({}), { resultsStatus: 'stale' });
	const wired = get.getMockImplementation()!;
	get.mockImplementation((path: string, init?: unknown) =>
		path.endsWith('/workspace')
			? new Promise((resolve) => setTimeout(() => resolve(wired(path, init)), 100))
			: wired(path, init)
	);

	await render(Harness, { client: new QueryClient() });

	await expect.poll(() => runCalls().length).toBe(1);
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

	const screen = await render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByRole('button', { name: /cancel/i })).toBeInTheDocument();
	expect(runCalls().length).toBe(0);
});

test('setup incomplete refuses the intent rather than queueing it', async () => {
	setUrl('/projects/p1/analysis?autorun=1');
	// Back to the draft defaults: country null and an unresolved region, i.e. 2 of 4.
	projectStore.config = { ...projectStore.config, country: null };
	wireGet(manifest({}), { resultsStatus: 'missing' });

	const screen = await render(Harness, { client: new QueryClient() });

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
	await render(Harness, { client });

	await expect.poll(() => goto.mock.calls.length).toBeGreaterThan(0);
	expect(runCalls().length).toBe(0);
});

test('a run the host cannot start yet says so, instead of spinning silently', async () => {
	// A capacity deferral changes no phase status by design, so the timeline shows
	// `pending` and nothing else — identical to a phase nobody has started. Without
	// the chip's queued state the run simply reads as hung, which is exactly how a box sitting
	// just under one worker's scratch budget burned hours of someone's afternoon.
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		workflow: {
			workflow_run_id: 'wf-waiting',
			status: 'running',
			scope: 'required',
			target_phase: 'data_preparation',
			waiting_reason:
				'not enough free disk for an apply worker: 23.1 GB free, and each worker is budgeted 40.0 GB',
			phases: [
				{
					id: 'ph-prepare',
					phase_key: 'data_preparation',
					position: 100,
					status: 'pending',
					steps_total: 0,
					steps_done: 0,
					warning_count: 0,
					freshness: 'stale'
				}
			]
		}
	});

	const screen = await render(Harness, { client: new QueryClient() });

	await expect
		.element(topChip(screen).getByRole('button', { name: /^Waiting for a free slot/ }))
		.toBeInTheDocument();
	expect(screen.getByText('Waiting for capacity').query()).toBeNull();
	// The number is the point: "waiting" alone is not actionable, and the person
	// looking at this screen is usually the one who can free the disk.
	await topChip(screen)
		.getByRole('button', { name: /Details$/ })
		.click();
	await expect.element(runPanel(screen).getByText(/23\.1 GB free/)).toBeInTheDocument();
});

// --- the map-first layout -----------------------------------------------------

test('no rail, no status bar: a side panel with the list and a Downloads drill-in', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const side = screen.getByRole('complementary', { name: 'Indicators' });
	await expect
		.element(side.getByRole('button', { name: 'Population density', exact: true }))
		.toBeInTheDocument();
	expect(screen.getByTestId('workflow-status-bar').query()).toBeNull();
	expect(screen.getByRole('progressbar', { name: 'Analysis run' }).query()).toBeNull();
	expect(screen.container.querySelector('[data-testid^="rail-icon-"]')).toBeNull();

	await side.getByRole('button', { name: 'Downloads' }).click();
	await expect.element(side.getByRole('heading', { name: 'Downloads' })).toBeVisible();
	expect(side.getByTestId('indicators-panel').query()).toBeNull();
	await side.getByRole('button', { name: 'Indicators' }).click();
	await expect.element(side.getByTestId('indicators-panel')).toBeVisible();
});

test('the layers open from the map control group, as the grouped list', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const control = screen.getByTestId('results-map').getByRole('button', { name: 'Input layers' });
	await control.click();
	const layers = screen.getByRole('dialog');
	await expect.element(layers.getByRole('searchbox', { name: 'Map layers' })).toBeVisible();
});

test('the legend starts folded, its opacity is the surface’s', async () => {
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const legend = screen.getByTestId('results-legend');
	await expect
		.element(legend.getByRole('button', { name: 'Classes' }))
		.toHaveAttribute('aria-expanded', 'false');
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-opacity', String(MAP_DEFAULTS.surfaceOpacity));
});

const indicatorPhase = (status: string, tasks: unknown[] = []) => ({
	id: 'p-ind',
	phase_key: 'indicator_computation',
	position: 200,
	status,
	steps_total: 1,
	steps_done: 1,
	warning_count: tasks.length ? 1 : 0,
	in_run: true,
	freshness: 'current',
	tasks
});
const failedStep = (slug: string) => ({
	id: `t-${slug}`,
	task_key: slug,
	task_kind: 'indicator_compute',
	node_ref: slug,
	required: false,
	status: 'failed',
	current_attempt_number: 1,
	error: 'boom'
});

test('a later data-only run keeps the failed mark; the legend says it and links to the log', async () => {
	// Review Focus 4: the dots come from the latest run that computed indicators.
	const dataOnly = {
		workflow_run_id: 'w2',
		status: 'succeeded',
		scope: 'phase_only',
		target_phase: 'data_preparation',
		phases: [
			{ ...indicatorPhase('not_started'), in_run: false },
			{ ...indicatorPhase('succeeded'), phase_key: 'data_preparation', id: 'p-prep' }
		]
	};
	const indicatorRun = {
		workflow_run_id: 'w1',
		status: 'succeeded',
		scope: 'required',
		target_phase: 'report_generation',
		phases: [indicatorPhase('succeeded')]
	};
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 },
		workflow: dataOnly,
		history: [dataOnly, indicatorRun],
		runDetails: {
			w2: dataOnly,
			w1: {
				...indicatorRun,
				phases: [indicatorPhase('succeeded', [failedStep('population_per_sqkm')])]
			}
		}
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const side = screen.getByRole('complementary', { name: 'Indicators' });
	await expect.element(side.getByLabelText("Couldn't compute")).toBeInTheDocument();

	const card = screen.getByTestId('indicator-failed');
	await expect.element(card.getByText("Couldn't compute this indicator")).toBeVisible();
	expect(card.getByRole('button', { name: /run again|retry/i }).query()).toBeNull();
	expect(screen.getByTestId('results-legend').query()).toBeNull();
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-visible', 'false');

	await card.getByRole('button', { name: 'See why' }).click();
	await expect.element(runPanel(screen)).toBeVisible();
});

test('an out-of-date indicator is marked on the list and on the legend', async () => {
	wireGet(manifest({ has_data: true, data_state: 'stale', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 },
		resultsStatus: 'stale',
		indicatorsAffected: [
			{
				node: 'indicator:population_per_sqkm',
				kind: 'indicator',
				status: 'will_update',
				reason_codes: ['indicator_settings_changed']
			}
		]
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const side = screen.getByRole('complementary', { name: 'Indicators' });
	await expect.element(side.getByLabelText('Out of date')).toBeInTheDocument();
	await expect
		.element(screen.getByTestId('results-legend').getByLabelText('Out of date'))
		.toBeInTheDocument();
});

test.each<[string, string, Parameters<typeof wireGet>[1], (() => void)?]>([
	[
		'setup incomplete',
		'Setup incomplete',
		{ indicators: [], resultsStatus: 'missing' },
		() => {
			projectStore.config = { ...projectStore.config, region: { kind: 'place' } };
		}
	],
	['failed', "Last run didn't finish", { indicators: [densityItem], resultsStatus: 'failed' }],
	[
		'waiting for capacity',
		'Waiting for a free slot',
		{
			indicators: [densityItem],
			workflow: {
				workflow_run_id: 'wq',
				status: 'running',
				scope: 'required',
				target_phase: 'data_preparation',
				waiting_reason: 'not enough free disk',
				phases: [{ ...indicatorPhase('pending'), phase_key: 'data_preparation' }]
			}
		}
	],
	['offline', 'Reconnecting…', { indicators: [densityItem], analysisStateError: true }]
])('%s: the chip says it, and the page carries no banner', async (_, says, opts, arrange) => {
	arrange?.();
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), opts);
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(Harness, { client });
	await expect
		.element(topChip(screen).getByRole('button', { name: `${says} Details` }))
		.toBeInTheDocument();
	for (const text of [
		'Setup incomplete',
		'Analysis stopped',
		'Waiting for capacity',
		'Reconnecting'
	])
		expect(pageArea(screen).getByText(text).query()).toBeNull();
});

test('phone: the map takes the screen, a pill opens the list', async () => {
	await page.viewport(375, 812);
	onTestFinished(() => page.viewport(1280, 800));
	const intersections = {
		...densityItem,
		slug: 'intersection_density',
		name: 'Intersection density',
		result_set_id: 'rs-2'
	};
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [intersections, densityItem],
		valuesByRsid: { 'rs-2': { c0: 5, c1: 9 }, 'rs-1': { c0: 1, c1: 2 } }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-map')).toBeInTheDocument();
	expect(screen.getByRole('complementary').query()).toBeNull();
	// The tour's panel steps point at the indicator button, with the sheet closed.
	for (const name of ['analysis-rail', 'analysis-indicator'])
		expect(screen.container.querySelectorAll(`[data-tour="${name}"]`)).toHaveLength(1);
	// One live region: the top bar's.
	expect(
		screen.container.querySelectorAll('[role="status"]:not([aria-hidden="true"])')
	).toHaveLength(1);

	await screen.getByRole('button', { name: 'Intersection density', exact: true }).click();
	const sheet = screen.getByRole('dialog', { name: 'Indicators' });
	await sheet.getByRole('button', { name: 'Population density', exact: true }).click();
	await expect.poll(() => screen.getByRole('dialog').elements()).toHaveLength(0);
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', painted('population_per_sqkm'));

	await topChip(screen)
		.getByRole('button', { name: /Details$/ })
		.click();
	await expect.element(screen.getByRole('dialog', { name: 'Run details' })).toBeVisible();
});

// --- marks follow the run --------------------------------------------------------

const indicatorRunState = (id: string, status: string, tasks: unknown[] = []) => ({
	workflow_run_id: id,
	status,
	scope: 'required',
	target_phase: 'indicator_computation',
	phases: [indicatorPhase(status, tasks)]
});
const doneStep = (slug: string) => ({ ...failedStep(slug), status: 'succeeded', error: null });
const failedDot = (screen: Awaited<ReturnType<typeof render>>) =>
	screen.getByRole('complementary', { name: 'Indicators' }).getByLabelText("Couldn't compute");

test('a watched run that fails puts the dot and the failed card up without a reload', async () => {
	const published = {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	};
	const running = indicatorRunState('w1', 'running');
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		...published,
		workflow: running,
		history: [running]
	});
	const client = new QueryClient();
	const screen = await render(Harness, { client });
	await expect.element(screen.getByTestId('results-legend')).toBeInTheDocument();

	const failed = indicatorRunState('w1', 'failed', [failedStep('population_per_sqkm')]);
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		...published,
		workflow: failed,
		history: [failed]
	});
	await client.invalidateQueries({ queryKey: ['project-workflow-state', 'p1'] });
	await expect.element(failedDot(screen)).toBeInTheDocument();
	await expect.element(screen.getByTestId('indicator-failed')).toBeVisible();
});

test('a failed indicator that now succeeds loses its dot; while the run goes, no marks', async () => {
	const published = {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	};
	const failed = indicatorRunState('w1', 'failed', [failedStep('population_per_sqkm')]);
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		...published,
		workflow: failed,
		history: [failed]
	});
	const client = new QueryClient();
	const screen = await render(Harness, { client });
	await expect.element(failedDot(screen)).toBeInTheDocument();

	// A new run: the list is plain while it goes.
	const running = indicatorRunState('w2', 'running');
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		...published,
		workflow: running,
		history: [running, failed]
	});
	await client.invalidateQueries({ queryKey: ['project-workflow-state', 'p1'] });
	await expect.element(failedDot(screen)).not.toBeInTheDocument();
	expect(screen.getByTestId('indicator-failed').query()).toBeNull();

	const done = indicatorRunState('w2', 'succeeded', [doneStep('population_per_sqkm')]);
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		...published,
		workflow: done,
		history: [done, failed]
	});
	await client.invalidateQueries({ queryKey: ['project-workflow-state', 'p1'] });
	await expect.element(screen.getByTestId('results-legend')).toBeInTheDocument();
	expect(failedDot(screen).query()).toBeNull();
});

test('a never-run project previews the catalog, greyed, and offers no downloads', async () => {
	const metric = (key: string, topic: string, topic_label: string) => ({
		key,
		label: key,
		summary: `What ${key} measures.`,
		unit_label: 'units',
		topic,
		topic_label,
		grains: [
			{ grain: 'grid_cell', slug: key, label: 'Map grid', unit_label: 'units', basis_note: '' }
		]
	});
	wireGet(manifest({ has_data: false, data_state: 'missing', layers: [] }), {
		indicators: [],
		resultsStatus: 'missing',
		families: [
			metric('Population density', 'walkability', 'Walkability'),
			metric('Walkability index', 'walkability', 'Walkability')
		]
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const side = screen.getByRole('complementary', { name: 'Indicators' });
	const preview = side.getByRole('group', { name: 'Indicators this analysis computes' });
	await expect.element(preview.getByText('Walkability index')).toBeVisible();
	await expect.element(preview).toHaveClass(/opacity-60/);
	expect(side.getByRole('searchbox').query()).toBeNull();
	expect(side.getByRole('button', { name: 'Downloads' }).query()).toBeNull();
});

// Access to a bar: its squares, its city figure and its areas. Every view answers
// with the threshold asked for (the published 500 m without one), so the figures
// say which distance they were read at.
// `generation`: which run published them; a later one has other ids and figures.
// A cafe, and walkability, which has no distance, beside it.
function wireAccess(generation = 1, walks: { distance?: false; none?: true } = {}) {
	const grid = 'pct_access_500m_bar_score';
	const areaSlug = 'area_pop_pct_access_500m_bar_score';
	const accessView = (query: AccessQuery, key: string) => {
		const walk = query.statistic === 'median_distance';
		const threshold = query.threshold_m ?? 500;
		const unit = query.unit ?? 'region';
		return {
			key,
			destination: key,
			destination_indefinite: `a ${key}`,
			unit,
			published: { threshold_m: 500, statistic: 'share_within' },
			exploratory: walk || threshold !== 500,
			horizon_m: 2000,
			area_files: [{ source_id: 'f1', name: 'areas.gpkg' }],
			groups:
				unit === 'region'
					? [{ feature_id: 'r', name: null, value: threshold / 10 }]
					: [
							{ feature_id: 'a', name: 'North', value: (threshold / 20) * generation },
							{ feature_id: 'b', name: 'South', value: 1 }
						],
			raster_key: unit === 'region' && threshold !== 1500 ? `view-${threshold}` : null,
			distance_raster_key: unit === 'region' && walks.distance !== false ? `${key}-walk` : null,
			no_result_raster_key: unit === 'region' && walks.none ? `${key}-none` : null,
			classes: query.breaks
				? {
						breaks: query.breaks,
						// Within a distance, the shares say which: 25 % and 75 % for 500 m, 40 % and
						// 60 % for 800 m.
						cells: walk
							? [...query.breaks, 0].map(() => 1)
							: [threshold, 2000 - threshold, 0, 0, 0],
						population: [...query.breaks, 0].map(() => 10)
					}
				: null
		};
	};
	const area = (id: string, name: string) => ({
		type: 'Feature',
		id,
		geometry: null,
		properties: { name, [areaSlug]: 7, area_population: 1000, analysed_share: 1 }
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [
			{
				...densityItem,
				slug: grid,
				name: 'Bar access',
				category: 'access',
				unit: 'percent_0_100',
				access_key: 'bar',
				result_set_id: `rs-grid-${generation}`
			},
			{
				...densityItem,
				slug: 'pct_access_500m_cafe_score',
				name: 'Cafe access',
				category: 'access',
				unit: 'percent_0_100',
				access_key: 'cafe',
				result_set_id: 'rs-cafe'
			},
			{ ...spreadItem, slug: 'walkability', name: 'Walkability', result_set_id: 'rs-walk' },
			cityMean,
			{
				...densityItem,
				slug: areaSlug,
				name: 'Bar access per area',
				result_grain: 'custom_area',
				access_key: 'bar',
				result_set_id: `rs-area-${generation}`
			}
		],
		families: [
			{
				key: 'sp_access_bar_score',
				label: 'Access to a bar',
				summary: 'A bar within a 500 m walk.',
				unit_label: '% with access',
				topic: 'access',
				topic_label: 'Access',
				grains: [
					{
						grain: 'grid_cell',
						slug: grid,
						label: 'Map grid',
						unit_label: 'Average access score of the street points (%)',
						basis_note: ''
					}
				]
			},
			...[
				{ key: 'cafe', label: 'Access to a cafe', slug: 'pct_access_500m_cafe_score' },
				{ key: 'walkability', label: 'Walkability', slug: 'walkability' }
			].map(({ key, label, slug }) => ({
				key,
				label,
				summary: '',
				unit_label: '',
				topic: 'access',
				topic_label: 'Access',
				grains: [{ grain: 'grid_cell', slug, label: 'Map grid', unit_label: '', basis_note: '' }]
			}))
		],
		values: { c0: 10, c1: 20 },
		cityFigures: [{ slug: 'pop_nh_pop_density', value: 2345 }],
		accessView,
		areaSummary: {
			type: 'FeatureCollection',
			file_overlaps: false,
			adds_up_to_region: true,
			shortfall: null,
			areas_population: 2000,
			region_population: 2000,
			indicators: [
				{
					slug: areaSlug,
					name: 'Bar access per area',
					unit: 'percent_0_100',
					copy_slug: grid,
					region_slug: null
				}
			],
			features: [area('a', 'North'), area('b', 'South')]
		}
	});
}

const viewCalls = () =>
	get.mock.calls
		.filter((call) => String(call[0]).endsWith('/access/{key}/view'))
		.map((call) => call[1]?.params?.query);

test('paints the square map from the view raster_key at the chosen threshold', async () => {
	localStorage.setItem('ghsci:access-threshold:p1:bar', '800');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	const raster = '/api/v1/projects/p1/rasters/view-800.json';

	await expect.element(map).toHaveAttribute('data-staged-url', raster);
	await screen.getByRole('button', { name: 'staged tiles loaded' }).click();
	await expect.element(map).toHaveAttribute('data-raster-url', raster);
	// The city figure at 800 m is the readout.
	await expect.element(screen.getByRole('button', { name: '80.0%' })).toBeVisible();
	await expect.element(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '800');

	// It speaks of the squares, so it goes when they are hidden.
	await screen.getByRole('button', { name: 'Hide indicator layer' }).click();
	await expect.element(screen.getByRole('slider')).not.toBeInTheDocument();
});

/** The legend's shares per class, as written: its squares, then its residents. */
const WITHIN_500 = ['25% 20%', '75% 20%', '0% 20%', '0% 20%', '0% 20%'];
const sharesIn = (screen: Awaited<ReturnType<typeof render>>) =>
	[...screen.getByTestId('results-legend').element().querySelectorAll('tbody tr')].map((row) =>
		[...row.querySelectorAll('td')].map((cell) => cell.textContent.trim()).join(' ')
	);

test('the legend within a distance: its title, its limits, and what a square’s value is', async () => {
	localStorage.setItem('ghsci:access-threshold:p1:bar', '800');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	const legend = screen.getByTestId('results-legend');

	await screen.getByRole('button', { name: 'staged tiles loaded' }).click();
	await expect.element(legend.getByText('Residents within 800 m (%)')).toBeVisible();
	await legend.getByRole('button', { name: 'Classes' }).click();
	await expect.element(legend.getByText('Residents within 800 m of a bar')).toBeVisible();
	await expect.element(legend.getByText('20–40%')).toBeVisible();
	await expect
		.element(legend.getByText('Uncoloured squares have no street points to measure from.'))
		.toBeVisible();
	await legend.getByRole('button', { name: 'About Residents within 800 m of a bar' }).click();
	await expect
		.element(screen.getByText(/^A square's value is the share of its street points within 800 m/))
		.toBeVisible();
});

test('area files follow the threshold', async () => {
	localStorage.setItem('ghsci:access-threshold:p1:bar', '800');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-legend')).toBeVisible();

	await screen.getByRole('button', { name: 'Custom areas' }).click();
	await screen.getByRole('combobox').selectOptions('Access to a bar');

	await expect.poll(viewCalls).toContainEqual({ threshold_m: 800, unit: 'area:f1' });
	// North holds the view's figure at 800 m (40), not the stored 7.
	const north = screen.getByRole('row', { name: /North/ });
	await expect.element(north.getByRole('cell', { name: '40', exact: true })).toBeVisible();
});

test('areas coloured by an access metric take the new run’s values', async () => {
	localStorage.setItem('ghsci:access-threshold:p1:bar', '800');
	wireAccess();
	const client = createAppQueryClient();
	const screen = await render(Harness, { client });
	await expect.element(screen.getByTestId('results-legend')).toBeVisible();
	await screen.getByRole('button', { name: 'Custom areas' }).click();
	await screen.getByRole('combobox').selectOptions('Access to a bar');
	const north = screen.getByRole('row', { name: /North/ });
	await expect.element(north.getByRole('cell', { name: '40', exact: true })).toBeVisible();

	wireAccess(2);
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });

	await expect.element(north.getByRole('cell', { name: '80', exact: true })).toBeVisible();
	await expect.element(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '800');
});

test('at the published distance the map keeps the published squares', async () => {
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	await expect.element(screen.getByRole('button', { name: '50.0%' })).toBeVisible();
	await expect
		.element(map)
		.toHaveAttribute('data-raster-url', '/r/pct_access_500m_bar_score/rs-grid-1.json');
	await expect.element(map).toHaveAttribute('data-staged-url', '');
});

test('a walking distance that cannot be read says so, on the published map', async () => {
	wireAccess();
	const answers = get.getMockImplementation()!;
	get.mockImplementation((path: string, init?: unknown) =>
		path.endsWith('/access/{key}/view')
			? Promise.resolve({
					data: undefined,
					error: { detail: 'boom' },
					response: { status: 500 }
				})
			: answers(path, init)
	);
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('access-failed')).toBeVisible();
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-visible', 'true');
	expect(screen.getByRole('slider').query()).toBeNull();
});

test('a view without a raster paints nothing, not the published squares, and says so', async () => {
	// 1500 m: the fake view has no raster there.
	localStorage.setItem('ghsci:access-threshold:p1:bar', '1500');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	const legend = screen.getByTestId('results-legend');
	await expect.element(legend.getByText('Residents within 1,500 m (%)')).toBeVisible();
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-raster-url', '');
	await expect.element(screen.getByTestId('map-blocked')).toBeVisible();
	// Below the threshold control, not under it.
	expect(screen.getByTestId('map-blocked').element().parentElement!.className).toContain('top-16');
});

// --- access read as a walking distance ----------------------------------------
type Screen = Awaited<ReturnType<typeof render>>;
const WALK = '/api/v1/projects/p1/rasters/bar-walk.json';
const choice = (screen: Screen, name: string) => screen.getByRole('radio', { name, exact: true });
/** The query of the address last written. */
const written = () =>
	Object.fromEntries((replaceState.mock.lastCall?.[0] as URL | undefined)?.searchParams ?? []);
async function paintsWalk(screen: Screen) {
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-staged-url', WALK);
	await screen.getByRole('button', { name: 'staged tiles loaded' }).click();
	await expect.element(map).toHaveAttribute('data-raster-url', WALK);
}

test('phone: one sheet has the distance and the colour key, and Details opens the rest', async () => {
	await page.viewport(375, 812);
	onTestFinished(() => page.viewport(1280, 800));
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	const sheet = screen.getByTestId('analysis-sheet');
	await expect.element(sheet.getByRole('button', { name: '50 m more' })).toBeVisible();
	const legend = sheet.getByTestId('results-legend');
	await expect.element(legend.getByText('Residents within 500 m (%)')).toBeVisible();
	expect(screen.getByTestId('legend-headline').query()).toBeNull();
	expect(sheet.getByRole('slider').query()).toBeNull();

	await legend.getByRole('button', { name: 'Details' }).click();
	await expect
		.element(legend.getByTestId('legend-headline'))
		.toHaveTextContent(
			'50.0% of residents live within 500 m (about 6 min on foot) of the nearest bar, walking along streets.'
		);
	await expect
		.element(sheet.getByRole('slider', { name: /^Walking distance/ }))
		.toBeInTheDocument();
	// Hidden from the sheet, the layer comes back from it.
	const shown = legend.getByRole('switch', { name: 'Show on the map' });
	await shown.click();
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-visible', 'false');
	await shown.click();
	await expect.element(map).toHaveAttribute('data-visible', 'true');

	await choice(screen, 'Distance').click();
	await expect.element(screen.getByTestId('legend-headline')).not.toBeInTheDocument();
	await expect.element(legend.getByRole('button', { name: 'Close' })).toBeVisible();
	await legend.getByRole('button', { name: 'Close' }).click();
	expect(sheet.getByRole('slider').query()).toBeNull();
});

test('phone: a metric without a distance has the sheet without its row', async () => {
	await page.viewport(375, 812);
	onTestFinished(() => page.viewport(1280, 800));
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const sheet = screen.getByTestId('analysis-sheet');
	await sheet.getByRole('button', { name: 'Details' }).click();
	expect(sheet.getByRole('radiogroup').query()).toBeNull();
	expect(sheet.getByRole('slider').elements()).toHaveLength(1);
	await expect.element(sheet.getByRole('slider', { name: 'Layer opacity' })).toBeInTheDocument();
});

test('choosing Distance paints the walking distance, and the address says so', async () => {
	setUrl('/projects/p1/analysis?metric=sp_access_bar_score');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByRole('button', { name: '50.0%' })).toBeVisible();
	expect(replaceState).not.toHaveBeenCalled();

	await choice(screen, 'Distance').click();
	expect(written()).toEqual({ metric: 'sp_access_bar_score', view: 'distance' });
	await paintsWalk(screen);
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-colors', scaleColours('access', 6, true).join());
	await expect
		.element(screen.getByRole('button', { name: 'Residents', exact: true }))
		.toBeVisible();
	expect(screen.getByRole('slider').query()).toBeNull();
	// Its classes, counted: two bars of 125 m up to 250 m.
	const legend = screen.getByTestId('results-legend');
	await expect
		.element(legend.getByRole('row').nth(1).getByRole('cell').first())
		.toHaveTextContent('12%');

	await choice(screen, 'Within').click();
	expect(written()).toEqual({ metric: 'sp_access_bar_score' });
	await expect.element(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '500');
});

test('?view=distance opens on the walking distance', async () => {
	setUrl('/projects/p1/analysis?view=distance');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(choice(screen, 'Distance')).toBeChecked();
	// Nothing was on the map to keep: it is painted at once.
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-raster-url', WALK);
});

test('Distance stays from one access indicator to the next, and the address follows', async () => {
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	await choice(screen, 'Distance').click();
	// No metric was in the address: the one on screen is written with the view.
	expect(written()).toEqual({ metric: 'sp_access_bar_score', view: 'distance' });

	await screen.getByRole('button', { name: 'Cafe', exact: true }).click();
	expect(written()).toEqual({ metric: 'cafe', view: 'distance' });
	await expect.element(choice(screen, 'Distance')).toBeChecked();
	await expect
		.poll(viewCalls)
		.toContainEqual(expect.objectContaining({ statistic: 'median_distance' }));
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-staged-url', '/api/v1/projects/p1/rasters/cafe-walk.json');
});

/** The walking distances are not answered until `release`, or are refused as `refusal`. */
function holdWalks(refusal?: { code: string; status: number }) {
	const answers = get.getMockImplementation()!;
	const waiting: (() => void)[] = [];
	get.mockImplementation((path: string, init?: { params?: { query?: AccessQuery } }) => {
		if (!init?.params?.query?.statistic) return answers(path, init);
		if (refusal)
			return Promise.resolve({
				data: undefined,
				error: { code: refusal.code },
				response: { status: refusal.status }
			});
		return new Promise((resolve) => waiting.push(() => resolve(answers(path, init))));
	});
	return {
		asked: () => waiting.length,
		release: () => waiting.splice(0).forEach((answer) => answer())
	};
}
const mapUrl = (screen: Screen) =>
	screen.getByTestId('results-map').element().getAttribute('data-raster-url');
const PUBLISHED = '/r/pct_access_500m_bar_score/rs-grid-1.json';
/** Every raster address the map is given from here on. */
function watchMap(screen: Screen) {
	const map = screen.getByTestId('results-map').element();
	const seen = [map.getAttribute('data-raster-url')];
	const observer = new MutationObserver(() => seen.push(map.getAttribute('data-raster-url')));
	observer.observe(map, { attributeFilter: ['data-raster-url'] });
	onTestFinished(() => observer.disconnect());
	return seen;
}

test('opened on Distance, the map waits for it and never shows the squares within 500 m', async () => {
	setUrl('/projects/p1/analysis?view=distance');
	wireAccess();
	const walks = holdWalks();
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	const seen = watchMap(screen);
	await expect.poll(walks.asked).toBe(1);
	await expect.element(map).toHaveAttribute('data-waiting', 'Loading Access to a bar…');
	expect(screen.getByTestId('results-legend').query()).toBeNull();
	expect(screen.getByTestId('map-blocked').query()).toBeNull();
	// The way back to Within is there meanwhile.
	await expect.element(choice(screen, 'Distance')).toBeChecked();

	walks.release();
	await expect.element(map).toHaveAttribute('data-raster-url', WALK);
	await expect.element(map).toHaveAttribute('data-waiting', '');
	expect(seen).toEqual(['', WALK]);
});

test.each([
	['cannot be read', { code: 'boom', status: 400 }, true],
	['is held by a run', { code: 'pipeline_running', status: 409 }, false]
])('opened on Distance, a distance that %s gives the published map', async (_, refusal, said) => {
	setUrl('/projects/p1/analysis?view=distance');
	wireAccess();
	holdWalks(refusal);
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-raster-url', PUBLISHED);
	await expect.element(map).toHaveAttribute('data-waiting', '');
	// It says what it is.
	await expect
		.element(screen.getByTestId('results-legend').getByText('Residents within 500 m (%)'))
		.toBeVisible();
	expect(screen.getByTestId('access-failed').query() !== null).toBe(said);
});

test('another indicator under Distance: the last walk stays whole until the next one is in', async () => {
	setUrl('/projects/p1/analysis?view=distance');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-raster-url', WALK);
	await expect.element(screen.getByRole('img', { name: 'Walk to the nearest bar' })).toBeVisible();
	const seen = watchMap(screen);
	const walks = holdWalks();

	await screen.getByRole('button', { name: 'Cafe', exact: true }).click();
	const next = screen.getByRole('button', { name: 'staged tiles loaded' });
	// The walk is asked for at once: the published squares are not loaded for it.
	await expect.poll(walks.asked).toBe(1);
	expect(map.element().getAttribute('data-staged-url')).toBe('');
	const stays = async () => {
		expect(mapUrl(screen)).toBe(WALK);
		await expect.element(map).toHaveAttribute('data-metric-label', 'Access to a bar');
		await expect.element(map).toHaveAttribute('data-waiting', 'Loading Access to a cafe…');
		await expect
			.element(screen.getByRole('img', { name: 'Walk to the nearest bar' }))
			.toBeVisible();
	};
	await stays();
	walks.release();
	const cafe = '/api/v1/projects/p1/rasters/cafe-walk.json';
	await expect.element(map).toHaveAttribute('data-staged-url', cafe);
	await stays();

	await next.click();
	await expect.element(map).toHaveAttribute('data-raster-url', cafe);
	await expect.element(map).toHaveAttribute('data-metric-label', 'Access to a cafe');
	await expect.element(map).toHaveAttribute('data-waiting', '');
	await expect.element(screen.getByRole('img', { name: 'Walk to the nearest cafe' })).toBeVisible();
	expect(seen).toEqual([WALK, cafe]);
});

test('another indicator whose distance will not come: the last walk stays until the published tiles are in', async () => {
	setUrl('/projects/p1/analysis?view=distance');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-raster-url', WALK);
	const seen = watchMap(screen);
	holdWalks({ code: 'precondition_failed', status: 409 });
	const cafe = painted('pct_access_500m_cafe_score');
	const next = screen.getByRole('button', { name: 'staged tiles loaded' });
	await screen.getByRole('button', { name: 'Cafe', exact: true }).click();
	await expect.element(map).toHaveAttribute('data-staged-url', cafe);
	expect(mapUrl(screen)).toBe(WALK);
	await next.click();
	await expect.element(map).toHaveAttribute('data-raster-url', cafe);

	// Back and again: that there is none is known from the first.
	await screen.getByRole('button', { name: 'Bar', exact: true }).click();
	await expect.element(map).toHaveAttribute('data-staged-url', WALK);
	await next.click();
	await expect.element(map).toHaveAttribute('data-raster-url', WALK);
	await screen.getByRole('button', { name: 'Cafe', exact: true }).click();
	await expect.element(map).toHaveAttribute('data-staged-url', cafe);
	expect(mapUrl(screen)).toBe(WALK);
	await next.click();
	await expect.element(map).toHaveAttribute('data-raster-url', cafe);
	expect(seen).toEqual([WALK, cafe, WALK, cafe]);
});

test('from the areas to the squares under Distance, the ones within 500 m are not shown', async () => {
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-raster-url', PUBLISHED);
	await screen.getByRole('button', { name: 'Custom areas' }).click();
	await screen.getByRole('combobox').selectOptions('Access to a bar');
	await expect.element(map).toHaveAttribute('data-visible', 'false');
	// Chosen over the areas: the squares' own distance has not been read.
	await choice(screen, 'Distance').click();
	await expect
		.element(screen.getByTestId('areas-legend').getByText('Walking distance (km)'))
		.toBeVisible();
	// It counts areas, and says nothing of squares.
	const areasLegend = screen.getByTestId('areas-legend');
	await areasLegend.getByRole('button', { name: 'Classes' }).click();
	await expect.element(areasLegend.getByRole('columnheader', { name: 'Areas' })).toBeVisible();
	expect(areasLegend.getByText(/squares/i).query()).toBeNull();
	const walks = holdWalks();
	const shown: (string | null)[] = [];
	const observer = new MutationObserver(() => {
		const { visible, rasterUrl } = (map.element() as HTMLElement).dataset;
		if (visible === 'true') shown.push(rasterUrl!);
	});
	observer.observe(map.element(), { attributes: true });
	onTestFinished(() => observer.disconnect());
	await screen.getByRole('combobox').selectOptions('');
	await expect.element(map).toHaveAttribute('data-visible', 'true');
	await expect.poll(walks.asked).toBe(1);
	walks.release();
	await expect.element(map).toHaveAttribute('data-raster-url', WALK);
	// It was watched: the squares did come back, as the walk only.
	expect(shown).toContain(WALK);
	expect(shown).not.toContain(PUBLISHED);
});

test('from an indicator without a distance, its chart stays until the walk is in', async () => {
	withPeople();
	setUrl('/projects/p1/analysis?metric=walkability&view=distance');
	wireAccess();
	const walks = holdWalks();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.poll(distribution).not.toBeNull();
	await screen.getByRole('button', { name: 'Bar', exact: true }).click();
	await expect.poll(walks.asked).toBe(1);
	// The two bars have the same place.
	expect(distribution()).not.toBeNull();
	expect(screen.getByRole('radio').query()).toBeNull();
	expect(mapUrl(screen)).toBe('/r/walkability/rs-walk.json');

	walks.release();
	await paintsWalk(screen);
	expect(distribution()).toBeNull();
	await expect.element(choice(screen, 'Distance')).toBeChecked();
});

test('colours, title, shares and chart change together, once both rasters are in', async () => {
	wireAccess(1, { none: true });
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	const legend = screen.getByTestId('results-legend');
	const within = scaleColours('access', 5).join();
	const old = async () => {
		await expect.element(legend.getByText('Residents within 500 m (%)')).toBeVisible();
		expect(map.element().getAttribute('data-colors')).toBe(within);
		expect(map.element().getAttribute('data-none-url')).toBe('');
		await expect.poll(() => sharesIn(screen)).toEqual(WITHIN_500);
		expect(screen.getByRole('button', { name: 'Residents', exact: true }).query()).toBeNull();
	};
	await old();
	await choice(screen, 'Distance').click();
	await expect.element(choice(screen, 'Distance')).toBeChecked();
	const none = '/api/v1/projects/p1/rasters/bar-none.json';
	await expect.element(map).toHaveAttribute('data-staged-none-url', none);
	await old();
	await screen.getByRole('button', { name: 'staged tiles loaded' }).click();
	await tick();
	await old();

	await screen.getByRole('button', { name: 'staged no-result squares loaded' }).click();
	await expect.element(map).toHaveAttribute('data-raster-url', WALK);
	expect(map.element().getAttribute('data-none-url')).toBe(none);
	expect(map.element().getAttribute('data-colors')).toBe(scaleColours('access', 6, true).join());
	await expect.element(legend.getByText('Walking distance (km)')).toBeVisible();
	// 125 m bars, added up to its classes.
	expect(sharesIn(screen)).toEqual([
		'12% 12%',
		'12% 12%',
		'24% 24%',
		'24% 24%',
		'24% 24%',
		'6% 6%'
	]);
	await expect
		.element(screen.getByRole('button', { name: 'Residents', exact: true }))
		.toBeVisible();
});

test('where no street point reached one, the squares without a result are the map', async () => {
	wireAccess(1, { distance: false, none: true });
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-raster-url', PUBLISHED);
	await choice(screen, 'Distance').click();
	const none = '/api/v1/projects/p1/rasters/bar-none.json';
	await expect.element(map).toHaveAttribute('data-staged-none-url', none);
	// Their tiles are waited for too.
	expect(mapUrl(screen)).toBe(PUBLISHED);
	await screen.getByRole('button', { name: 'staged no-result squares loaded' }).click();
	await expect.element(map).toHaveAttribute('data-none-url', none);
	expect(mapUrl(screen)).toBe('');
	expect(screen.getByTestId('map-blocked').query()).toBeNull();
	expect(screen.getByTestId('map-failed').query()).toBeNull();
});

/** The TileJSON of the rasters whose address holds `part` is gone, until `back`. */
function pruned(part: string) {
	let gone = true;
	apiFetch.mockImplementation((url: string) =>
		Promise.resolve(
			gone && url.includes(part) ? new Response('', { status: 404 }) : Response.json({ tiles: [] })
		)
	);
	return { back: () => (gone = false) };
}
const isWithin = async (screen: Screen) => {
	await expect
		.element(screen.getByTestId('results-legend').getByText('Residents within 500 m (%)'))
		.toBeVisible();
	expect(mapUrl(screen)).toBe(PUBLISHED);
	expect(screen.getByTestId('map-failed').query()).toBeNull();
};

test('a walk whose raster is gone never takes the map; after the run it does', async () => {
	wireAccess();
	const screen = await render(Harness, { client: createAppQueryClient() });
	await isWithin(screen);
	const seen = watchMap(screen);
	const raster = pruned('bar-walk');
	const answers = get.getMockImplementation()!;
	let running = false;
	let refused = 0;
	get.mockImplementation((path: string, init?: { params?: { query?: AccessQuery } }) => {
		if (!init?.params?.query?.statistic) return answers(path, init);
		if (running) {
			refused += 1;
			return Promise.resolve({
				data: undefined,
				error: { code: 'pipeline_running' },
				response: { status: 409 }
			});
		}
		// It answers once, before the run takes the project.
		running = true;
		return answers(path, init);
	});
	await choice(screen, 'Distance').click();
	await expect.poll(() => refused).toBeGreaterThan(0);
	await isWithin(screen);
	expect(screen.getByTestId('access-failed').query()).toBeNull();
	await expect.element(choice(screen, 'Distance')).toBeChecked();

	raster.back();
	get.mockImplementation(answers);
	await expect
		.poll(() => screen.getByTestId('results-map').element().getAttribute('data-staged-url'), {
			timeout: 8000
		})
		.toBe(WALK);
	await paintsWalk(screen);
	expect(seen).toEqual([PUBLISHED, WALK]);
});

test('a walk whose raster is gone for good leaves the map, and says so', async () => {
	wireAccess();
	const screen = await render(Harness, { client: createAppQueryClient() });
	await isWithin(screen);
	const seen = watchMap(screen);
	pruned('bar-walk');
	await choice(screen, 'Distance').click();
	await expect.element(screen.getByTestId('access-failed')).toBeVisible();
	await isWithin(screen);
	expect(seen).toEqual([PUBLISHED]);
	// The view was read again for it, once.
	expect(viewCalls().filter((query) => query?.statistic)).toHaveLength(2);
});

test.each(['walk', 'none'])(
	'opened on Distance, with its %s raster gone, the published map comes',
	async (part) => {
		setUrl('/projects/p1/analysis?view=distance');
		wireAccess(1, { none: true });
		pruned(`bar-${part}`);
		const screen = await render(Harness, { client: createAppQueryClient() });
		await expect.element(screen.getByTestId('access-failed')).toBeVisible();
		await isWithin(screen);
	}
);

test('a distance whose raster is gone goes back to the one on the map', async () => {
	localStorage.setItem('ghsci:access-threshold:p1:bar', '800');
	wireAccess();
	pruned('view-800');
	const screen = await render(Harness, { client: createAppQueryClient() });
	await expect.element(screen.getByTestId('access-failed')).toBeVisible();
	await isWithin(screen);
	await expect.element(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '500');
});

test('the published raster of an access metric that cannot be read says so', async () => {
	wireAccess();
	pruned('rs-grid');
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const screen = await render(Harness, { client });
	await expect.element(screen.getByRole('button', { name: '50.0%' })).toBeVisible();
	await expect.element(screen.getByTestId('map-failed')).toBeVisible();
});

test('back to the indicator still on the map, there is nothing to wait for', async () => {
	setUrl('/projects/p1/analysis?metric=walkability&view=distance');
	wireAccess();
	const walks = holdWalks();
	const screen = await render(Harness, { client: new QueryClient() });
	const map = screen.getByTestId('results-map');
	await expect.element(map).toHaveAttribute('data-raster-url', '/r/walkability/rs-walk.json');
	await screen.getByRole('button', { name: 'Bar', exact: true }).click();
	await expect.poll(walks.asked).toBe(1);
	await expect.element(map).toHaveAttribute('data-waiting', 'Loading Access to a bar…');

	await screen.getByRole('button', { name: 'Walkability', exact: true }).click();
	// Well under the time a raster is given.
	await expect.poll(() => map.element().getAttribute('data-waiting'), { timeout: 1000 }).toBe('');
	expect(mapUrl(screen)).toBe('/r/walkability/rs-walk.json');
});

test('the shares follow the slider with the map, not before it', async () => {
	localStorage.setItem('ghsci:access-threshold:p1:bar', '800');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-legend')).toBeVisible();
	await expect.poll(() => sharesIn(screen)).toEqual(WITHIN_500);
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-staged-url', '/api/v1/projects/p1/rasters/view-800.json');
	expect(sharesIn(screen)).toEqual(WITHIN_500);
	await screen.getByRole('button', { name: 'staged tiles loaded' }).click();
	await expect.poll(() => sharesIn(screen)[0]).toBe('40% 20%');
});

test('picking an indicator within a distance leaves the address alone', async () => {
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByRole('button', { name: '50.0%' })).toBeVisible();
	await screen.getByRole('button', { name: 'Cafe', exact: true }).click();
	expect(replaceState).not.toHaveBeenCalled();
});

test('Back opens the map the address names, not the one it was first opened on', async () => {
	// The router gives the entry's first address as `page.url`.
	setUrl('/projects/p1/analysis?layer=population');
	setShallowUrl('/projects/p1/analysis?metric=cafe&view=distance');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(choice(screen, 'Distance')).toBeChecked();
	await expect
		.poll(() => mapped(screen.getByRole('button', { name: 'Cafe', exact: true })))
		.toBe(true);
	// The layer the address no longer names does not hide it.
	await expect.element(screen.getByTestId('results-map')).toHaveAttribute('data-visible', 'true');
	// A later link is another address.
	setUrl('/projects/p1/analysis?metric=sp_access_bar_score');
	await expect
		.poll(() => mapped(screen.getByRole('button', { name: 'Bar', exact: true })))
		.toBe(true);
});

test('an address that names an indicator names the one picked, back on Within too', async () => {
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	await choice(screen, 'Distance').click();
	await choice(screen, 'Within').click();
	expect(written()).toEqual({ metric: 'sp_access_bar_score' });
	await screen.getByRole('button', { name: 'Cafe', exact: true }).click();
	expect(written()).toEqual({ metric: 'cafe' });
});

test('?view=distance on an indicator without a distance shows it as ever', async () => {
	withPeople();
	setUrl('/projects/p1/analysis?metric=walkability&view=distance');
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.poll(distribution).not.toBeNull();
	await expect
		.element(screen.getByTestId('results-map'))
		.toHaveAttribute('data-raster-url', '/r/walkability/rs-walk.json');
	expect(screen.getByRole('radio').query()).toBeNull();
	expect(viewCalls()).toEqual([]);
});

test('while a run holds the project, Distance keeps the present map and then answers', async () => {
	wireAccess();
	const screen = await render(Harness, { client: createAppQueryClient() });
	await expect.element(screen.getByRole('button', { name: '50.0%' })).toBeVisible();
	const answers = get.getMockImplementation()!;
	holdWalks({ code: 'pipeline_running', status: 409 });
	await choice(screen, 'Distance').click();
	await expect
		.poll(viewCalls)
		.toContainEqual(expect.objectContaining({ statistic: 'median_distance' }));
	const map = screen.getByTestId('results-map');
	await expect.element(choice(screen, 'Distance')).toBeChecked();
	expect(screen.getByTestId('access-failed').query()).toBeNull();
	expect(map.element().getAttribute('data-staged-url')).toBe('');
	await expect
		.element(map)
		.toHaveAttribute('data-raster-url', '/r/pct_access_500m_bar_score/rs-grid-1.json');

	get.mockImplementation(answers);
	await expect
		.poll(() => map.element().getAttribute('data-staged-url'), { timeout: 5000 })
		.toBe(WALK);
});

test('the areas take the walking distance, and a picked measure is in the address', async () => {
	wireAccess();
	const screen = await render(Harness, { client: new QueryClient() });
	await choice(screen, 'Distance').click();
	await screen.getByRole('button', { name: 'Walkability', exact: true }).click();
	await screen.getByRole('button', { name: 'Custom areas' }).click();
	await screen.getByRole('combobox').selectOptions('Access to a bar');
	expect(written()).toEqual({ metric: 'sp_access_bar_score', view: 'distance' });
	await expect.poll(viewCalls).toContainEqual({ statistic: 'median_distance', unit: 'area:f1' });
	await expect
		.element(screen.getByRole('columnheader', { name: 'Walking distance', exact: true }))
		.toBeVisible();
	await expect
		.element(screen.getByRole('row', { name: /North/ }).getByRole('cell').first())
		.toHaveTextContent('25 m');
});

// --- the distribution of residents over the painted metric --------------------
const spreadItem: ListItem = {
	...densityItem,
	distribution: { city_slug: 'pop_nh_pop_density', target: null }
};
const cityMean: ListItem = {
	...cityItem,
	slug: 'pop_nh_pop_density',
	result_set_id: 'rs-mean'
};
const distribution = () => document.querySelector('[data-slot="metric-distribution"]');
const withPeople = () =>
	fetchClasses.mockImplementation((_projectId, rsid, breaks) =>
		Promise.resolve({
			resultSetId: rsid,
			breaks: [...breaks],
			cells: [...breaks.map(() => 1), 1],
			population: [...breaks.map(() => 10), 10] as unknown as null
		})
	);

test('a metric with a distribution shows it with its city figure, until the surface is hidden', async () => {
	withPeople();
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [spreadItem, cityMean],
		values: { c0: 1000, c1: 3000 },
		cityFigures: [{ slug: 'pop_nh_pop_density', value: 2345 }]
	});
	const screen = await render(Harness, { client: new QueryClient() });
	// This project has no custom areas: the city figures are read all the same.
	await expect.element(screen.getByRole('button', { name: 'Average 2.3k' })).toBeVisible();
	expect(document.querySelector('[data-slot="metric-headline"]')).toBeNull();

	const legend = screen.getByTestId('results-legend');
	await legend.getByRole('button', { name: 'Hide indicator layer' }).click();
	await expect.poll(distribution).toBeNull();
	await legend.getByRole('button', { name: 'Show indicator layer' }).click();
	await expect.poll(distribution).not.toBeNull();
});

const headline = () => document.querySelector('[data-slot="metric-headline"]');

test('a metric without a distribution says its city figure in a sentence, not a chart', async () => {
	withPeople();
	const grid: ListItem = {
		...densityItem,
		slug: 'grid_green_cover_pct',
		name: 'Green cover',
		unit: '%'
	};
	const city: ListItem = { ...cityMean, slug: 'green_cover_pct', unit: '%' };
	const grain = (item: ListItem, label: string) => ({
		grain: item.result_grain as string,
		slug: item.slug as string,
		label,
		unit_label: '%',
		basis_note: 'Measured directly for this area, not averaged from smaller ones.'
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [grid, city],
		families: [
			{
				key: 'green_cover_pct',
				label: 'Green cover',
				summary: 'Green cover.',
				unit_label: '%',
				topic: 'green_space',
				topic_label: 'Vegetation',
				grains: [grain(grid, 'Map grid'), grain(city, 'Whole city')]
			}
		],
		values: { c0: 10, c1: 30 },
		cityFigures: [{ slug: 'green_cover_pct', value: 42 }]
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByText('of the study area is green in satellite images'))
		.toBeVisible();
	expect(headline()?.textContent).toContain('42%');
	expect(distribution()).toBeNull();
});

test('a metric without a distribution shows none, and reads no city figure', async () => {
	withPeople();
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [densityItem, cityMean],
		values: { c0: 1000, c1: 3000 }
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('results-legend')).toBeVisible();
	await expect.poll(() => fetchClasses.mock.calls.length).toBeGreaterThan(0);
	expect(distribution()).toBeNull();
	expect(get.mock.calls.filter((c) => String(c[0]).endsWith('/city-summary'))).toEqual([]);
});

test('a failed indicator shows no distribution', async () => {
	withPeople();
	const failed = indicatorRunState('w1', 'failed', [failedStep('population_per_sqkm')]);
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [spreadItem, cityMean],
		values: { c0: 1000, c1: 3000 },
		cityFigures: [{ slug: 'pop_nh_pop_density', value: 2345 }],
		workflow: failed,
		history: [failed]
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('indicator-failed')).toBeVisible();
	expect(distribution()).toBeNull();
});

test('another metric brings its own distribution with it', async () => {
	// Answers that take a moment, as over a network: the chart must follow each one
	// without waiting for something else to redraw the page.
	fetchClasses.mockImplementation(async (_projectId, rsid, breaks) => {
		await new Promise((done) => setTimeout(done, 40));
		return {
			resultSetId: rsid,
			breaks: [...breaks],
			cells: [...breaks.map(() => 1), 1],
			population: [...breaks.map(() => 10), 10] as unknown as null
		};
	});
	const walk = 'local_walkability';
	const family = (key: string, label: string) => ({
		key,
		label,
		summary: '',
		unit_label: '',
		topic: 'walkability',
		topic_label: 'Walkability',
		grains: [{ grain: 'grid_cell', slug: key, label: 'Map grid', unit_label: '', basis_note: '' }]
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [
			spreadItem,
			cityMean,
			{ ...cityMean, slug: 'pop_walkability', result_set_id: 'rs-city-pop_walkability' },
			{
				...spreadItem,
				slug: walk,
				name: 'Walkability',
				result_set_id: 'rs-walk',
				distribution: { city_slug: 'pop_walkability', target: null }
			}
		],
		families: [family('population_per_sqkm', 'Population density'), family(walk, 'Walkability')],
		valuesByRsid: { 'rs-1': { c0: 1000, c1: 3000 }, 'rs-walk': { c0: 1, c1: 9 } },
		cityFigures: [
			{ slug: 'pop_nh_pop_density', value: 2345 },
			{ slug: 'pop_walkability', value: 678 }
		]
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByRole('button', { name: 'Average 2.3k' })).toBeVisible();
	expect(document.querySelector('[data-slot="metric-headline"]')).toBeNull();

	await screen.getByRole('button', { name: 'Walkability', exact: true }).click();
	await expect.element(screen.getByRole('button', { name: 'Average 678' })).toBeVisible();
	await screen.getByRole('button', { name: 'Population density', exact: true }).click();
	await expect.element(screen.getByRole('button', { name: 'Average 2.3k' })).toBeVisible();
	expect(document.querySelector('[data-slot="metric-headline"]')).toBeNull();

	// Back to a metric already read: every answer is there at once.
	await screen.getByRole('button', { name: 'Walkability', exact: true }).click();
	await expect.element(screen.getByRole('button', { name: 'Average 678' })).toBeVisible();
});

test('two metrics on the same fixed scale never mix their people', async () => {
	const other = 'heat_two';
	const share = { 'rs-1': [100, 1], 'rs-two': [1, 100] } as Record<string, number[]>;
	fetchClasses.mockImplementation(async (_projectId, rsid, breaks) => {
		await new Promise((done) => setTimeout(done, rsid === 'rs-two' ? 200 : 0));
		const [first, rest] = share[rsid as string];
		return {
			resultSetId: rsid,
			breaks: [...breaks],
			cells: [...breaks.map(() => 1), 1],
			population: [first, ...breaks.map(() => rest)] as unknown as null
		};
	});
	const family = (key: string, label: string) => ({
		key,
		label,
		summary: '',
		unit_label: '',
		topic: 'urban_heat',
		topic_label: 'Heat',
		grains: [{ grain: 'grid_cell', slug: key, label: 'Map grid', unit_label: '', basis_note: '' }]
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [
			{ ...spreadItem, unit: 'score_0_100' },
			cityMean,
			{ ...cityMean, slug: 'two', result_set_id: 'rs-city-two' },
			{
				...spreadItem,
				unit: 'score_0_100',
				slug: other,
				result_set_id: 'rs-two',
				distribution: { city_slug: 'two', target: null }
			}
		],
		families: [family('population_per_sqkm', 'Heat one'), family(other, 'Heat two')],
		valuesByRsid: { 'rs-1': { c0: 10, c1: 90 }, 'rs-two': { c0: 20, c1: 80 } },
		cityFigures: [
			{ slug: 'pop_nh_pop_density', value: 23 },
			{ slug: 'two', value: 67 }
		]
	});
	const screen = await render(Harness, { client: new QueryClient() });
	const seen = () => {
		const bars = [...(distribution()?.querySelectorAll('[data-bar]') ?? [])];
		const tall = bars.map((bar) => Number(bar.getAttribute('height')));
		return `${distribution()?.querySelector('button')?.textContent?.trim()} first ${
			tall[0] > tall[1] ? 'tall' : 'short'
		}`;
	};
	await expect.poll(seen).toMatch(/^Average 23(\.0)? first tall$/);
	const states = new Set<string>();
	const watch = setInterval(() => states.add(seen()), 10);
	await screen.getByRole('button', { name: 'Heat two', exact: true }).click();
	await expect.poll(seen, { timeout: 5000 }).toMatch(/^Average 67(\.0)? first short$/);
	clearInterval(watch);
	// Only ever one metric or the other, whole.
	for (const state of states) expect(state).toMatch(/Average (23\S* first tall|67\S* first short)/);
});

// The settings autosave is debounced by a second. A run started inside that second
// (the top bar's Run from a Settings page lands here with `?autorun=1`) used to be
// planned from the draft the server still held: the settings before the last edit.
test('a run started over an unsaved edit saves the draft first', async () => {
	setUrl('/projects/p1/analysis?autorun=1');
	wireGet(manifest({}), { resultsStatus: 'missing' });
	projectStore.config = { ...projectStore.config, name: 'Edited a moment ago' };
	await tick();
	expect(projectStore.syncStatus).toBe('saving');
	put.mockClear();

	await render(Harness, { client: new QueryClient() });

	await expect.poll(() => runCalls().length).toBe(1);
	const saved = put.mock.calls.findIndex(
		(call) => (call[1] as { body: { name: string } }).body.name === 'Edited a moment ago'
	);
	expect(saved, 'the edit was not saved before the run was started').toBeGreaterThanOrEqual(0);
	const run = post.mock.calls.findIndex((call) => String(call[0]).endsWith('/workflow-runs'));
	expect(put.mock.invocationCallOrder[saved]).toBeLessThan(post.mock.invocationCallOrder[run]);
});

test('a run is not started while the draft cannot be saved', async () => {
	setUrl('/projects/p1/analysis?autorun=1');
	wireGet(manifest({}), { resultsStatus: 'missing' });
	put.mockResolvedValue({ error: { code: 'conflict' }, response: { status: 409 } });
	onTestFinished(() => void put.mockResolvedValue({ error: undefined }));
	const error = vi.spyOn(toast, 'error');
	vi.spyOn(console, 'error').mockImplementation(() => {});
	projectStore.config = { ...projectStore.config, name: 'Never saved' };
	await tick();

	await render(Harness, { client: new QueryClient() });

	await expect.poll(() => error.mock.calls.length).toBeGreaterThan(0);
	expect(runCalls().length).toBe(0);
});

// A published grid metric with a city figure and no distribution, as a heat or green one.
function wireHeadline(
	ids: { grid: string; city: string; written?: boolean },
	opts: { status?: string; slugs?: [string, string]; shared?: boolean } = {}
) {
	const [gridSlug, citySlug] = opts.slugs ?? ['grid_green_cover_pct', 'green_cover_pct'];
	const grid: ListItem = {
		...densityItem,
		slug: gridSlug,
		name: 'Green cover',
		unit: '%',
		result_set_id: ids.grid,
		...(ids.written === false && { raster_url: null })
	};
	const city: ListItem = {
		...cityMean,
		slug: citySlug,
		unit: '%',
		result_set_id: ids.city
	};
	const grain = (item: ListItem, label: string) => ({
		grain: item.result_grain as string,
		slug: item.slug as string,
		label,
		unit_label: '%',
		basis_note: 'Measured on 1 km squares.',
		shared_squares: !!opts.shared
	});
	wireGet(manifest({ has_data: true, data_state: 'current', layers: [gridLayer] }), {
		indicators: [grid, city],
		families: [
			{
				key: citySlug,
				label: 'Green cover',
				summary: 'Green cover.',
				unit_label: '%',
				topic: 'green_space',
				topic_label: 'Vegetation',
				grains: [grain(grid, 'Map grid'), grain(city, 'Whole city')]
			}
		],
		values: { c0: 10, c1: 30 },
		cityFigures: [{ slug: citySlug, value: 42 }],
		resultsStatus: opts.status,
		mapLayersStatus: 'current'
	});
}

test('the sentence goes while the map still shows the previous results', async () => {
	// The run has published its figures and not yet its rasters.
	const client = new QueryClient();
	wireHeadline({ grid: 'rs-1', city: 'rs-city' });
	const screen = await render(Harness, { client });
	await expect.poll(headline).not.toBeNull();

	wireHeadline({ grid: 'rs-2', city: 'rs-city-2', written: false }, { status: 'running' });
	await client.invalidateQueries({ queryKey: ['project-workspace', 'p1'] });
	await expect.element(screen.getByText(/Showing previous results/)).toBeVisible();
	await expect.poll(headline).toBeNull();
});

test('the sentence reads results out of date as the Overview does', async () => {
	// Out of date as a project, with no mark on this metric.
	wireHeadline(
		{ grid: 'rs-1', city: 'rs-city' },
		{
			status: 'incomplete',
			slugs: [
				'local_nh_population_density_meets_threshold',
				'pop_pct_nh_population_density_meets_threshold'
			]
		}
	);
	await render(Harness, { client: new QueryClient() });
	await expect
		.poll(() => headline()?.textContent)
		.toContain('meet the density threshold set for the project');
});

test('a map on a coarser grid says it in the legend, and not again under About', async () => {
	wireHeadline({ grid: 'rs-1', city: 'rs-city' }, { shared: true });
	const screen = await render(Harness, { client: new QueryClient() });
	const legend = screen.getByTestId('results-legend');
	await expect.element(legend.getByText('Measured on 1 km squares.')).toBeVisible();
	await legend.getByRole('button', { name: /^About/ }).click();
	await expect.element(screen.getByText('% \u00b7 Map grid')).toBeVisible();
	expect(document.body.textContent!.split('Measured on 1 km squares.')).toHaveLength(2);
});
