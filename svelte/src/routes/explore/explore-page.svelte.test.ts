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
// Stub the map + panel so the page renders without MapLibre/WebGL.
vi.mock('$lib/components/explore/LayerMap.svelte', async () => ({
	default: (await import('$lib/test/LayerMapStub.svelte')).default
}));
vi.mock('$lib/components/explore/LayerPanel.svelte', async () => ({
	default: (await import('$lib/test/LayerPanelStub.svelte')).default
}));

// Triggering an apply now registers the run with the global tracker, which opens
// an SSE EventSource — stub it so tests make no real connections.
class NoopEventSource {
	addEventListener() {}
	close() {}
}

import Harness from './ExplorePageTestHarness.svelte';
import { projectStore } from '$lib/stores/project.svelte';
import { activeRun } from '$lib/stores/activeRun.svelte';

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
		version: null,
		has_data: false,
		pipeline_running: false,
		compute_running: false,
		data_state: 'current',
		last_run: null,
		layers: [],
		...partial
	};
}

const sampleLayer = {
	type_slug: 'grid_cell',
	name: 'Population',
	transport: 'geojson',
	count: 1,
	render_as: 'fill',
	color: '#000',
	z_index: 1,
	minzoom: 0,
	cluster: false,
	default_visible: true,
	scenario_aware: false,
	choropleth_attribute: 'population_total',
	choropleth_stats: {
		attribute: 'population_total',
		min: 1,
		max: 12,
		percentiles: [1, 4, 8, 12]
	},
	geojson_url: '/x',
	tile_url_template: null
};

// Route api.GET by path; runs resolve as already-succeeded so polling settles.
function wireGet(m: Manifest) {
	get.mockImplementation((path: string) => {
		if (path.endsWith('/layers')) return Promise.resolve({ data: m, error: undefined });
		if (path.includes('/region'))
			return Promise.resolve({ data: { bbox: [0, 0, 1, 1] }, error: undefined });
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
	localStorage.clear();
	get.mockReset();
	post.mockReset();
	post.mockResolvedValue({
		data: { run_id: 'r1' },
		error: undefined,
		response: { status: 202 }
	});
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'Test City' };
});

test('empty → auto-applies exactly once on open', async () => {
	wireGet(manifest({ data_state: 'missing' }));
	render(Harness, { client: new QueryClient() });
	await expect.poll(() => post.mock.calls.length).toBe(1);
	// Settle: the once-guard + the succeeded run must not produce a second apply.
	await new Promise((r) => setTimeout(r, 80));
	expect(post.mock.calls.length).toBe(1);
	expect(post.mock.calls[0][0]).toBe('/api/v1/projects/{project_id}/apply');
});

test('stale → auto-rebuilds once', async () => {
	wireGet(manifest({ data_state: 'stale', has_data: true, version: 'h1', layers: [sampleLayer] }));
	render(Harness, { client: new QueryClient() });
	await expect.poll(() => post.mock.calls.length).toBe(1);
});

test('fresh → no auto-apply; map shown; Rebuild map triggers cached apply', async () => {
	wireGet(
		manifest({ data_state: 'current', has_data: true, version: 'h1', layers: [sampleLayer] })
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('layer-map')).toBeInTheDocument();
	await expect.element(screen.getByTestId('explore-map-status')).toBeInTheDocument();
	await expect.element(screen.getByTestId('explore-floating-legend')).toBeInTheDocument();
	await expect.element(screen.getByText('Population')).toBeInTheDocument();
	expect(post).not.toHaveBeenCalled();
	await screen.getByRole('button', { name: /rebuild map/i }).click();
	await expect.poll(() => post.mock.calls.length).toBe(1);
	expect(post.mock.calls[0][1].params.query.refresh).toBe(false);
});

test('fresh → hidden population layer hides the floating legend but keeps status', async () => {
	wireGet(
		manifest({
			data_state: 'current',
			has_data: true,
			version: 'h1',
			layers: [{ ...sampleLayer, default_visible: false }]
		})
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('layer-map')).toBeInTheDocument();
	await expect.element(screen.getByTestId('explore-map-status')).toBeInTheDocument();
	expect(document.querySelector('[data-testid="explore-floating-legend"]')).toBeNull();
});

test('fresh → refresh sources is an advanced confirmed apply', async () => {
	wireGet(
		manifest({ data_state: 'current', has_data: true, version: 'h1', layers: [sampleLayer] })
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('layer-map')).toBeInTheDocument();

	await screen.getByRole('button', { name: /more build actions/i }).click();
	await expect
		.element(screen.getByRole('menuitem', { name: /refresh sources and rebuild/i }))
		.toBeInTheDocument();
	await screen.getByRole('menuitem', { name: /refresh sources and rebuild/i }).click();
	expect(post).not.toHaveBeenCalled();

	await expect.element(screen.getByText(/this rebuild may take longer/i)).toBeInTheDocument();
	await screen.getByRole('button', { name: /refresh and rebuild/i }).click();
	await expect.poll(() => post.mock.calls.length).toBe(1);
	expect(post.mock.calls[0][1].params.query.refresh).toBe(true);
});

test('failed → no auto-apply; Retry triggers apply', async () => {
	wireGet(
		manifest({
			data_state: 'failed',
			last_run: { run_id: 'r0', status: 'failed', error: 'boom' }
		})
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/build failed/i)).toBeInTheDocument();
	expect(post).not.toHaveBeenCalled();
	await screen.getByRole('button', { name: /retry/i }).click();
	await expect.poll(() => post.mock.calls.length).toBe(1);
});

test('failed GTFS missing date points to public transport settings', async () => {
	const error =
		"worker crashed: UnresolvableConfigError: GTFS first source entry must declare 'representative_date' (YYYYMMDD) in params";
	get.mockImplementation((path: string) => {
		if (path.endsWith('/layers'))
			return Promise.resolve({
				data: manifest({
					data_state: 'failed',
					last_run: { run_id: 'r0', status: 'failed', error }
				}),
				error: undefined
			});
		if (path.includes('/region'))
			return Promise.resolve({ data: { bbox: [0, 0, 1, 1] }, error: undefined });
		if (path.includes('/tasks'))
			return Promise.resolve({
				data: {
					items: [{ node_ref: 'derived.gtfs.derive', status: 'failed', error }]
				},
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});

	const screen = render(Harness, { client: new QueryClient() });
	await expect
		.element(screen.getByText(/public transport is missing a representative service date/i))
		.toBeInTheDocument();
	const link = screen.getByRole('link', { name: /edit public transport/i });
	await expect.element(link).toHaveAttribute('href', '/settings/gtfs');
});

test('incomplete → finish-configuring prompt; no apply', async () => {
	wireGet(manifest({ data_state: 'incomplete' }));
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/finish configuring/i)).toBeInTheDocument();
	await new Promise((r) => setTimeout(r, 80));
	expect(post).not.toHaveBeenCalled();
});

test('building → renders the per-step checklist with labels + descriptions', async () => {
	// A running build: the manifest reports building + an in-flight run, and the
	// run's task list drives the checklist (region done, network running, the
	// rest pending).
	get.mockImplementation((path: string) => {
		if (path.endsWith('/layers'))
			return Promise.resolve({
				data: manifest({
					data_state: 'running',
					pipeline_running: true,
					last_run: { run_id: 'r1', status: 'running', error: null }
				}),
				error: undefined
			});
		if (path.includes('/region'))
			return Promise.resolve({ data: { bbox: [0, 0, 1, 1] }, error: undefined });
		if (path.includes('/tasks'))
			return Promise.resolve({
				data: {
					items: [
						{ node_ref: 'derived.region.derive', status: 'succeeded' },
						{ node_ref: 'derived.network.derive', status: 'running' },
						{ node_ref: 'derived.accessibility.derive', status: 'pending' }
					]
				},
				error: undefined
			});
		if (path.includes('/runs/'))
			return Promise.resolve({
				data: {
					status: 'running',
					task_counts: { total: 3, succeeded: 1, failed: 0, skipped: 0, cancelled: 0 }
				},
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});

	const screen = render(Harness, { client: new QueryClient() });
	// Overall progress line (N of total complete).
	await expect.element(screen.getByText(/1 of 3 steps complete/i)).toBeInTheDocument();
	// Each step's friendly label + description render (unique to the checklist).
	await expect.element(screen.getByText('Study area')).toBeInTheDocument();
	await expect
		.element(screen.getByText(/Constructing the pedestrian street network/i))
		.toBeInTheDocument();
	await expect
		.element(screen.getByText(/Computing walkable access from each sample point/i))
		.toBeInTheDocument();
});

test('compute_running → Explore just shows the map (no overlay, no build steps)', async () => {
	// An indicator run doesn't touch the map (it reads the same ingested layers), so
	// Explore must render the MAP cleanly — no "building" step checklist (the demo
	// bug) AND no "Computing indicators…" overlay (that belongs to the top-bar badge,
	// which is suppressed on this route anyway).
	wireGet(
		manifest({
			data_state: 'current',
			has_data: true,
			version: 'h1',
			layers: [sampleLayer],
			compute_running: true,
			last_run: { run_id: 'apply1', status: 'succeeded', error: null }
		})
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('layer-map')).toBeInTheDocument();
	// No in-map compute overlay and no "building" path; no auto-apply either.
	expect(screen.getByText(/computing indicators/i).query()).toBeNull();
	expect(screen.getByText(/indicators are computing/i).query()).toBeNull();
	expect(screen.getByText(/building map data/i).query()).toBeNull();
	await new Promise((r) => setTimeout(r, 60));
	expect(post).not.toHaveBeenCalled();
});

test('warm project switch clears old layer state and renders the new project map version', async () => {
	const p1Layer = { ...sampleLayer, count: 1, geojson_url: '/p1-grid' };
	const p2Layer = { ...sampleLayer, count: 2, geojson_url: '/p2-grid' };
	get.mockImplementation((path: string, opts?: { params?: { path?: { project_id?: string } } }) => {
		const id = opts?.params?.path?.project_id ?? projectStore.id;
		if (path.endsWith('/layers')) {
			return Promise.resolve({
				data: manifest({
					project_id: id,
					data_state: 'current',
					has_data: true,
					version: id === 'p2' ? 'h2' : 'h1',
					layers: [id === 'p2' ? p2Layer : p1Layer]
				}),
				error: undefined
			});
		}
		if (path.includes('/region'))
			return Promise.resolve({
				data: { bbox: id === 'p2' ? [2, 2, 3, 3] : [0, 0, 1, 1] },
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});

	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('layer-map')).toHaveAttribute('data-project', 'p1');
	await expect.element(screen.getByTestId('layer-map')).toHaveAttribute('data-version', 'h1');
	await expect.element(screen.getByTestId('layer-map')).toHaveAttribute('data-layers', '1');

	projectStore.id = 'p2';

	await expect.element(screen.getByTestId('layer-map')).toHaveAttribute('data-project', 'p2');
	await expect.element(screen.getByTestId('layer-map')).toHaveAttribute('data-version', 'h2');
	await expect.element(screen.getByTestId('layer-map')).toHaveAttribute('data-layers', '1');
});
