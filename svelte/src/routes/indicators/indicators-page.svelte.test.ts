import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Controllable GET/POST (hoisted so the mock factory can see them).
const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: {
		GET: get,
		POST: post,
		PUT: vi.fn().mockResolvedValue({ error: undefined })
	}
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
// The page hands runs to the global tracker, which opens an SSE EventSource —
// stub it so tests don't make real connections; progress detail still comes
// from the mocked run/tasks polling.
class NoopEventSource {
	addEventListener() {}
	close() {}
}

import Harness from './IndicatorsPageTestHarness.svelte';
import { projectStore } from '$lib/stores/project.svelte';
import { activeRun } from '$lib/stores/activeRun.svelte';

type Listing = {
	items: Array<{
		slug: string;
		name: string;
		description?: string | null;
		category: string | null;
		result_grain: string;
		unit: string | null;
		computed: boolean;
		result_set_id: string | null;
		completed_at: string | null;
		network_mode: string | null;
	}>;
	ingested: boolean;
	network_mode: string;
};

function listing(partial: Partial<Listing> = {}): Listing {
	return {
		items: [
			{
				slug: 'population_per_sqkm',
				name: 'Population density',
				category: null,
				result_grain: 'grid_cell',
				unit: 'people_per_km2',
				computed: false,
				result_set_id: null,
				completed_at: null,
				network_mode: null
			}
		],
		ingested: true,
		network_mode: 'walking',
		...partial
	};
}

// The page now joins the per-slug listing to the catalog metric-family projection
// (/catalog/metrics) to render one row per metric. Synthesize one singleton family
// per listing item so every slug maps to a row (these fixtures are single-grain).
function metricsFor(body: Listing) {
	return {
		items: body.items.map((it) => ({
			key: it.slug,
			name: it.name,
			category: it.category,
			default_grain: it.result_grain,
			grains: [{ grain: it.result_grain, slug: it.slug }]
		}))
	};
}

// Route api.GET by path; runs resolve as already-succeeded so polling settles.
// `analysisState` is the shared staleness oracle; default undefined → the page
// treats nothing as stale (existing tests). Pass a partial state to exercise the
// stale-reset presentation.
function wireGet(body: Listing, analysisState?: unknown) {
	get.mockImplementation((path: string) => {
		if (path.endsWith('/indicators')) return Promise.resolve({ data: body, error: undefined });
		if (path.endsWith('/catalog/metrics'))
			return Promise.resolve({ data: metricsFor(body), error: undefined });
		if (path.endsWith('/analysis/state'))
			return Promise.resolve({ data: analysisState, error: undefined });
		if (path.includes('/tasks')) return Promise.resolve({ data: { items: [] }, error: undefined });
		if (path.includes('/runs/'))
			return Promise.resolve({
				data: {
					status: 'succeeded',
					task_counts: { total: 1, succeeded: 1, failed: 0, skipped: 0, cancelled: 0 }
				},
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});
}

beforeEach(() => {
	vi.stubGlobal('EventSource', NoopEventSource);
	activeRun.clear();
	activeRun.lastFinished = null; // clear() preserves it by design; reset for isolation
	get.mockReset();
	post.mockReset();
	// The reconcile endpoint returns the single next run it launched + its kind.
	// Default: map layers current → it launches an indicator_only compute.
	post.mockResolvedValue({
		data: {
			run_id: 'r1',
			project_id: 'p1',
			run_kind: 'indicator_only',
			status: 'pending',
			state: null
		},
		error: undefined,
		response: { status: 202 }
	});
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'Test City' };
});

test('renders the catalog with computed badges and the summary count', async () => {
	wireGet(
		listing({
			items: [
				{
					slug: 'population_per_sqkm',
					name: 'Population density',
					category: null,
					result_grain: 'grid_cell',
					unit: 'people_per_km2',
					computed: true,
					result_set_id: 'rs1',
					completed_at: '2026-06-12T10:00:00Z',
					network_mode: 'walking'
				},
				{
					slug: 'local_walkability',
					name: 'Local walkability',
					category: null,
					result_grain: 'grid_cell',
					unit: null,
					computed: false,
					result_set_id: null,
					completed_at: null,
					network_mode: null
				}
			]
		})
	);
	const screen = render(Harness, { client: new QueryClient() });
	// Family cards are EXPANDED by default, so rows render without expanding.
	await expect.element(screen.getByText('/ 2 indicators computed')).toBeInTheDocument();
	await expect.element(screen.getByText('Population density')).toBeInTheDocument();
	await expect.element(screen.getByText('Computed', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText('Not computed')).toBeInTheDocument();
	// Listing alone never launches a run.
	expect(post).not.toHaveBeenCalled();
});

test('the primary run action reconciles and hands the run to the global tracker', async () => {
	wireGet(listing());
	const screen = render(Harness, { client: new QueryClient() });
	await screen
		.getByRole('button', { name: /run analysis|update analysis|re-run analysis/i })
		.click();
	await expect.poll(() => post.mock.calls.length).toBe(1);
	expect(post.mock.calls[0][0]).toBe('/api/v1/projects/{project_id}/analysis/run');
	// The reconciler launched an indicator_only run; it's tracked globally under that
	// kind (survives navigation). Completion-driven invalidation lives in the app shell.
	await expect.poll(() => activeRun.runId).toBe('r1');
	await expect.poll(() => activeRun.kind).toBe('indicator_only');
	// The SAME pill stays in place and transitions to the live run indicator; the
	// global badge is suppressed on this route, so no duplicate. ONE label — the
	// pill no longer renames itself per internal phase.
	await expect
		.element(screen.getByRole('button', { name: /running analysis/i }))
		.toBeInTheDocument();
});

test('when map layers are stale, the run action starts the ingest then auto-advances to indicators', async () => {
	// Reconcile launches the single next run: an ingest first (map_layers stale).
	// When that apply succeeds, the client advances ONCE more — the server then
	// launches the indicator compute. This is the apply→indicators convergence.
	const staleState = {
		project_id: 'p1',
		map_layers: { status: 'stale', run_id: null, reason_codes: ['region_changed'] },
		indicators: { status: 'stale', run_id: null, reason_codes: [] },
		results: { status: 'stale', run_id: null, reason_codes: [] },
		overall_status: 'stale',
		reasons: [],
		active_run_id: null
	};
	get.mockImplementation((path: string) => {
		if (path.endsWith('/indicators')) return Promise.resolve({ data: listing(), error: undefined });
		if (path.endsWith('/catalog/metrics'))
			return Promise.resolve({ data: metricsFor(listing()), error: undefined });
		if (path.endsWith('/analysis/state'))
			return Promise.resolve({ data: staleState, error: undefined });
		if (path.includes('/tasks')) return Promise.resolve({ data: { items: [] }, error: undefined });
		// The followed apply run polls as already succeeded → drives the auto-advance.
		if (path.includes('/runs/'))
			return Promise.resolve({
				data: {
					status: 'succeeded',
					task_counts: { total: 1, succeeded: 1, failed: 0, skipped: 0, cancelled: 0 }
				},
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});
	// First reconcile → ingest (apply); second → compute (indicator_only).
	post
		.mockResolvedValueOnce({
			data: {
				run_id: 'apply-1',
				project_id: 'p1',
				run_kind: 'apply',
				status: 'pending',
				state: null
			},
			error: undefined,
			response: { status: 202 }
		})
		.mockResolvedValueOnce({
			data: {
				run_id: 'ind-1',
				project_id: 'p1',
				run_kind: 'indicator_only',
				status: 'pending',
				state: null
			},
			error: undefined,
			response: { status: 202 }
		});

	const screen = render(Harness, { client: new QueryClient() });
	await screen
		.getByRole('button', { name: /run analysis|update analysis|re-run analysis/i })
		.click();
	// Two reconcile calls: the ingest, then (after it succeeds) the indicator compute.
	await expect.poll(() => post.mock.calls.length).toBe(2);
	await expect.poll(() => activeRun.runId).toBe('ind-1');
	await expect.poll(() => activeRun.kind).toBe('indicator_only');
});

test('live run progress flips a row to Computed before the listing refetches', async () => {
	// Listing NEVER reports the indicator computed; only the in-flight run's task
	// status does. Drives the live-progress overlay (the page can't refetch the
	// listing mid-run — it 409s while the run holds the project DB).
	const body = listing({
		items: [
			{
				slug: 'population_per_sqkm',
				name: 'Population density',
				category: 'population',
				result_grain: 'grid_cell',
				unit: 'people_per_km2',
				computed: false,
				result_set_id: null,
				completed_at: null,
				network_mode: null
			}
		]
	});
	get.mockImplementation((path: string) => {
		if (path.endsWith('/indicators')) return Promise.resolve({ data: body, error: undefined });
		if (path.endsWith('/catalog/metrics'))
			return Promise.resolve({ data: metricsFor(body), error: undefined });
		if (path.includes('/tasks'))
			return Promise.resolve({
				data: { items: [{ node_ref: 'population_per_sqkm', status: 'succeeded' }] },
				error: undefined
			});
		// Stays 'running' (non-terminal) → no terminal refetch; the row can only
		// turn Computed via the live task overlay.
		if (path.includes('/runs/'))
			return Promise.resolve({
				data: {
					status: 'running',
					task_counts: { total: 1, succeeded: 1, failed: 0, skipped: 0, cancelled: 0 }
				},
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});
	const screen = render(Harness, { client: new QueryClient() });
	// Family cards are expanded by default — the row is visible without expanding.
	// Before the run: the only status is the idle "Not computed" icon.
	await expect.element(screen.getByText('Not computed')).toBeInTheDocument();
	await screen
		.getByRole('button', { name: /run analysis|update analysis|re-run analysis/i })
		.click();
	// The run reports the task succeeded → the row shows Computed live, and the
	// summary count advances, even though the listing still says computed:false.
	await expect.element(screen.getByText('Computed', { exact: true })).toBeInTheDocument();
});

test('a re-run resets a previously-computed row to pending until this run recomputes it', async () => {
	// Listing reports the indicator already computed (from a prior run). A new run
	// is in flight with the task still pending — the live status must OVERRIDE the
	// stale green so the page reflects THIS run's progress, not 100% done.
	const body = listing({
		items: [
			{
				slug: 'population_per_sqkm',
				name: 'Population density',
				category: 'population',
				result_grain: 'grid_cell',
				unit: 'people_per_km2',
				computed: true,
				result_set_id: 'rs1',
				completed_at: '2026-06-12T10:00:00Z',
				network_mode: 'walking'
			}
		]
	});
	get.mockImplementation((path: string) => {
		if (path.endsWith('/indicators')) return Promise.resolve({ data: body, error: undefined });
		if (path.endsWith('/catalog/metrics'))
			return Promise.resolve({ data: metricsFor(body), error: undefined });
		if (path.includes('/tasks'))
			return Promise.resolve({
				data: { items: [{ node_ref: 'population_per_sqkm', status: 'pending' }] },
				error: undefined
			});
		if (path.includes('/runs/'))
			return Promise.resolve({
				data: {
					status: 'running',
					task_counts: { total: 1, succeeded: 0, failed: 0, skipped: 0, cancelled: 0 }
				},
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});
	const screen = render(Harness, { client: new QueryClient() });
	// Family cards are expanded by default — the row is visible without expanding.
	// Before the re-run: the listing's persisted result shows Computed.
	await expect.element(screen.getByText('Computed', { exact: true })).toBeInTheDocument();
	await screen
		.getByRole('button', { name: /run analysis|update analysis|re-run analysis/i })
		.click();
	// During the re-run the live 'pending' task overrides the stale green.
	await expect.element(screen.getByText('Pending')).toBeInTheDocument();
});

test('catalog always renders even before anything is ingested (0/N, no Explore gate)', async () => {
	// The list is the registered-indicator catalog — always available. A fresh
	// project simply reads 0/N with the Compute action; no dead-end Explore prompt.
	wireGet(
		listing({
			ingested: false,
			items: [
				{
					slug: 'population_per_sqkm',
					name: 'Population density',
					category: null,
					result_grain: 'grid_cell',
					unit: 'people_per_km2',
					computed: false,
					result_set_id: null,
					completed_at: null,
					network_mode: null
				}
			]
		})
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('/ 1 indicators computed')).toBeInTheDocument();
	await expect.element(screen.getByText('Population density')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('button', { name: /run analysis|update analysis|re-run analysis/i }))
		.toBeInTheDocument();
	expect(screen.getByText(/nothing has been ingested yet/i).query()).toBeNull();
});

test('stale settings MARK the catalog out of date without erasing what was computed', async () => {
	// The regression this guards: the page used to rewrite every row to
	// `computed: false` with a cleared timestamp whenever the verdict went stale, so
	// a one-parameter edit read "0 of 1" for results that were still stored and
	// still renderable. The API never claimed they were gone — `computed` comes from
	// the deduped serving view of succeeded result sets, independent of the config
	// fingerprint. Staleness is marked by the banner, not by erasing the evidence.
	wireGet(
		listing({
			items: [
				{
					slug: 'population_per_sqkm',
					name: 'Population density',
					category: null,
					result_grain: 'grid_cell',
					unit: 'people_per_km2',
					computed: true,
					result_set_id: 'rs1',
					completed_at: '2026-06-12T10:00:00Z',
					network_mode: 'walking'
				}
			]
		}),
		{
			project_id: 'p1',
			map_layers: { status: 'current', run_id: null, reason_codes: [] },
			indicators: { status: 'stale', run_id: null, reason_codes: ['indicator_settings_changed'] },
			results: { status: 'stale', run_id: null, reason_codes: [] },
			overall_status: 'stale',
			reasons: [],
			active_run_id: null
		}
	);
	const screen = render(Harness, { client: new QueryClient() });
	// The row keeps its real status; only the banner says the settings moved on.
	await expect.element(screen.getByText('Computed', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText(/these results are out of date/i)).toBeInTheDocument();
	// The banner explains; the command lives once, in the top bar.
	await expect
		.element(screen.getByRole('button', { name: /update analysis/i }))
		.toBeInTheDocument();
	expect(screen.getByRole('alert').getByRole('button').query()).toBeNull();
	expect(screen.getByText('Not computed').query()).toBeNull();
});

test('a failed trigger surfaces the problem message', async () => {
	wireGet(listing());
	post.mockResolvedValue({
		data: undefined,
		error: { detail: 'no schedulable indicators', code: 'no_schedulable_indicators' },
		response: { status: 422 }
	});
	const screen = render(Harness, { client: new QueryClient() });
	await screen
		.getByRole('button', { name: /run analysis|update analysis|re-run analysis/i })
		.click();
	await expect.element(screen.getByText(/no schedulable indicators/i)).toBeInTheDocument();
});

test('a finished APPLY run is NOT rendered here as an indicator failure', async () => {
	// Regression: lastFinished is global and set for every run kind. A failed apply
	// (ingest) tracked from Explore must not surface on Indicators as "indicators
	// failed" — the page attaches its detail view only to indicator_only runs.
	wireGet(listing());
	activeRun.lastFinished = {
		runId: 'apply-1',
		status: 'failed',
		projectId: 'p1',
		kind: 'apply'
	};
	const screen = render(Harness, { client: new QueryClient() });
	// The catalog renders normally — no indicator failure/interrupted box.
	await expect.element(screen.getByText(/indicators computed/i)).toBeInTheDocument();
	expect(screen.getByText(/some indicators failed/i).query()).toBeNull();
	expect(screen.getByText(/computation was interrupted/i).query()).toBeNull();
});

test('an orphaned indicator run is shown as interrupted, not failed indicators', async () => {
	const body = listing();
	get.mockImplementation((path: string) => {
		if (path.endsWith('/indicators')) return Promise.resolve({ data: body, error: undefined });
		if (path.endsWith('/catalog/metrics'))
			return Promise.resolve({ data: metricsFor(body), error: undefined });
		if (path.includes('/tasks'))
			return Promise.resolve({
				data: {
					items: [
						{
							node_ref: 'sp_distance_fresh_food_market_m',
							status: 'failed',
							error: 'orphaned'
						}
					]
				},
				error: undefined
			});
		if (path.includes('/runs/'))
			return Promise.resolve({
				data: {
					status: 'failed',
					error: 'orphaned',
					task_counts: { total: 1, succeeded: 0, failed: 1, skipped: 0, cancelled: 0 }
				},
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});

	const screen = render(Harness, { client: new QueryClient() });
	await screen
		.getByRole('button', { name: /run analysis|update analysis|re-run analysis/i })
		.click();

	await expect
		.element(screen.getByText(/indicator computation was interrupted/i))
		.toBeInTheDocument();
	await expect.element(screen.getByText(/run it again to resume/i)).toBeInTheDocument();
	expect(screen.getByText(/some indicators failed/i).query()).toBeNull();
});

test('each indicator row shows a help button revealing its description', async () => {
	wireGet(
		listing({
			items: [
				{
					slug: 'population_per_sqkm',
					name: 'Population density',
					description: 'People per square kilometre at each grid cell.',
					category: null,
					result_grain: 'grid_cell',
					unit: 'people_per_km2',
					computed: false,
					result_set_id: null,
					completed_at: null,
					network_mode: null
				}
			]
		})
	);
	const screen = render(Harness, { client: new QueryClient() });
	const help = screen.getByRole('button', { name: /what this measures/i });
	await expect.element(help).toBeInTheDocument();
	// The natural-language description is revealed on open.
	await help.click();
	await expect
		.element(screen.getByText('People per square kilometre at each grid cell.'))
		.toBeInTheDocument();
});
