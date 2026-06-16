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

import Harness from './IndicatorsPageTestHarness.svelte';
import { projectStore } from '$lib/stores/project.svelte';

type Listing = {
	items: Array<{
		slug: string;
		name: string;
		category: string | null;
		result_grain: string;
		unit: string | null;
		computed: boolean;
		result_set_id: string | null;
		completed_at: string | null;
		network_mode: string | null;
		is_legacy?: boolean;
		variant_slug?: string | null;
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

// Route api.GET by path; runs resolve as already-succeeded so polling settles.
function wireGet(body: Listing) {
	get.mockImplementation((path: string) => {
		if (path.endsWith('/indicators')) return Promise.resolve({ data: body, error: undefined });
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
	get.mockReset();
	post.mockReset();
	post.mockResolvedValue({
		data: {
			run_id: 'r1',
			project_id: 'p1',
			snapshot_id: 's1',
			status: 'pending',
			indicator_count: 1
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
	// Overall summary is always visible; rows live in family cards that are
	// collapsed by default — expand to assert row content.
	await expect.element(screen.getByText('/ 2 indicators computed')).toBeInTheDocument();
	await screen.getByRole('button', { name: /other/i }).click();
	await expect.element(screen.getByText('Population density')).toBeInTheDocument();
	await expect.element(screen.getByText('Computed', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText('Not computed')).toBeInTheDocument();
	// Listing alone never launches a run.
	expect(post).not.toHaveBeenCalled();
});

test('a modern↔legacy pair renders as one logical row with a legacy badge', async () => {
	wireGet(
		listing({
			items: [
				{
					slug: 'sp_access_market_score',
					name: 'Market access',
					category: 'accessibility',
					result_grain: 'sample_point',
					unit: 'score_0_1',
					computed: true,
					result_set_id: 'rs1',
					completed_at: '2026-06-12T10:00:00Z',
					network_mode: 'walking',
					is_legacy: false,
					variant_slug: 'sp_access_market_score__legacy'
				},
				{
					slug: 'sp_access_market_score__legacy',
					name: 'Market access (legacy)',
					category: 'accessibility',
					result_grain: 'sample_point',
					unit: 'score_0_1',
					computed: false,
					result_set_id: null,
					completed_at: null,
					network_mode: null,
					is_legacy: true,
					variant_slug: 'sp_access_market_score'
				}
			]
		})
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('/ 1 indicators computed')).toBeInTheDocument();
	// Expand the family card (collapsed by default).
	await screen.getByRole('button', { name: /accessibility/i }).click();
	// The pair collapses to ONE row keyed by the modern slug — the legacy name
	// never gets its own row, and the summary counts the pair once.
	await expect.element(screen.getByText('Market access')).toBeInTheDocument();
	expect(screen.getByText('Market access (legacy)').query()).toBeNull();
	// A faint "legacy" badge signals the twin exists (parity comparison lives in Results).
	await expect.element(screen.getByText('legacy', { exact: true })).toBeInTheDocument();
});

test('Compute button POSTs the indicator run and invalidates on terminal', async () => {
	wireGet(listing());
	const screen = render(Harness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /compute indicators/i }).click();
	await expect.poll(() => post.mock.calls.length).toBe(1);
	expect(post.mock.calls[0][0]).toBe('/api/v1/projects/{project_id}/indicators/run');
	// The (instantly-succeeded) run is polled once, then the listing refetches.
	await expect
		.poll(() => get.mock.calls.filter((c) => c[0].endsWith('/indicators')).length, {
			timeout: 4000
		})
		.toBeGreaterThan(1);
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
	await screen.getByRole('button', { name: /population/i }).click();
	// Before the run: the only status is the idle "Not computed" icon.
	await expect.element(screen.getByText('Not computed')).toBeInTheDocument();
	await screen.getByRole('button', { name: /compute indicators/i }).click();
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
	await screen.getByRole('button', { name: /population/i }).click();
	// Before the re-run: the listing's persisted result shows Computed.
	await expect.element(screen.getByText('Computed', { exact: true })).toBeInTheDocument();
	await screen.getByRole('button', { name: /compute indicators/i }).click();
	// During the re-run the live 'pending' task overrides the stale green.
	await expect.element(screen.getByText('Pending')).toBeInTheDocument();
});

test('not ingested → prompt to build from Explore instead of the summary', async () => {
	wireGet(listing({ ingested: false, items: [] }));
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/nothing has been ingested yet/i)).toBeInTheDocument();
});

test('a failed trigger surfaces the problem message', async () => {
	wireGet(listing());
	post.mockResolvedValue({
		data: undefined,
		error: { detail: 'no schedulable indicators', code: 'no_schedulable_indicators' },
		response: { status: 422 }
	});
	const screen = render(Harness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /compute indicators/i }).click();
	await expect.element(screen.getByText(/no schedulable indicators/i)).toBeInTheDocument();
});

test('an orphaned indicator run is shown as interrupted, not failed indicators', async () => {
	const body = listing();
	get.mockImplementation((path: string) => {
		if (path.endsWith('/indicators')) return Promise.resolve({ data: body, error: undefined });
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
	await screen.getByRole('button', { name: /compute indicators/i }).click();

	await expect
		.element(screen.getByText(/indicator computation was interrupted/i))
		.toBeInTheDocument();
	await expect.element(screen.getByText(/run it again to resume/i)).toBeInTheDocument();
	expect(screen.getByText(/some indicators failed/i).query()).toBeNull();
});
