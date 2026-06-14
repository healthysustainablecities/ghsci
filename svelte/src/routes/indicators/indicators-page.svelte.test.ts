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
	await expect.element(screen.getByText('Population density')).toBeInTheDocument();
	await expect.element(screen.getByText('1 of 2 indicators computed')).toBeInTheDocument();
	await expect.element(screen.getByText('Computed', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText('Not computed')).toBeInTheDocument();
	// Listing alone never launches a run.
	expect(post).not.toHaveBeenCalled();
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
