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
// `data_state` IS the map_layers component of analysis state (see
// api/routes/layers.py), so the two are derived from one input here — a fixture
// where they disagree would test a state the server cannot produce.
function wireGet(m: Manifest) {
	get.mockImplementation((path: string) => {
		if (path.endsWith('/layers')) return Promise.resolve({ data: m, error: undefined });
		if (path.includes('/analysis/state'))
			return Promise.resolve({
				data: {
					project_id: 'p1',
					map_layers: { status: m.data_state, run_id: null, reason_codes: [] },
					indicators: { status: m.data_state, run_id: null, reason_codes: [] },
					results: { status: m.data_state, run_id: null, reason_codes: [] },
					overall_status: m.data_state,
					reasons: [],
					active_run_id: null
				},
				error: undefined
			});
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
		// `run_kind` + `status` are what POST /analysis/run returns; the apply route
		// ignores them, so one shape serves both launchers.
		data: { run_id: 'r1', run_kind: 'apply', status: 'running' },
		error: undefined,
		response: { status: 202 }
	});
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'Test City' };
});

// The regression these two guard: opening this page used to fire POST /apply from
// a mount effect, so navigating to "look at the map" silently began a ~15-minute
// job. A navigation is a safe request (RFC 9110 §9.2.1); the run is now explicit.
test('empty → opening the page starts nothing, and offers the run', async () => {
	wireGet(manifest({ data_state: 'missing' }));
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByRole('button', { name: /run analysis/i })).toBeInTheDocument();
	// Settle well past the window the old auto-fire effect used.
	await new Promise((r) => setTimeout(r, 120));
	expect(post).not.toHaveBeenCalled();
});

test('empty → Run analysis launches through the shared reconciler', async () => {
	wireGet(manifest({ data_state: 'missing' }));
	const screen = render(Harness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /run analysis/i }).click();
	await expect.poll(() => post.mock.calls.length).toBe(1);
	// Not POST /apply: the server picks ingest-vs-compute, so this button means the
	// same thing as the one on the dashboard.
	expect(post.mock.calls[0][0]).toBe('/api/v1/projects/{project_id}/analysis/run');
});

test('stale → opening the page starts nothing', async () => {
	wireGet(manifest({ data_state: 'stale', has_data: true, version: 'h1', layers: [sampleLayer] }));
	render(Harness, { client: new QueryClient() });
	await new Promise((r) => setTimeout(r, 120));
	expect(post).not.toHaveBeenCalled();
});

test('stale with data → the map still renders, under an Update analysis action', async () => {
	// Stale does NOT mean "show nothing". The layers on disk are the previous run's
	// output and stay viewable; only the label changes.
	wireGet(manifest({ data_state: 'stale', has_data: true, version: 'h1', layers: [sampleLayer] }));
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('layer-map')).toBeInTheDocument();
	await expect
		.element(screen.getByRole('button', { name: /update analysis/i }))
		.toBeInTheDocument();
});

test('fresh → no run on open; map shown; the primary action re-runs with cached sources', async () => {
	wireGet(
		manifest({ data_state: 'current', has_data: true, version: 'h1', layers: [sampleLayer] })
	);
	const screen = render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByTestId('layer-map')).toBeInTheDocument();
	await expect.element(screen.getByTestId('explore-map-status')).toBeInTheDocument();
	await expect.element(screen.getByTestId('explore-floating-legend')).toBeInTheDocument();
	await expect.element(screen.getByText('Population')).toBeInTheDocument();
	expect(post).not.toHaveBeenCalled();
	// Already current, so the reconciler would no-op — the button forces the run
	// instead of reading as dead.
	await screen.getByRole('button', { name: /re-run analysis/i }).click();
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

	await screen.getByRole('button', { name: /more run actions/i }).click();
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

// --- diagnostics-driven failure presentation ---------------------------------
//
// These replace deriving the failure view from `/runs/{id}/tasks`, whose only
// detail was a raw exception string rendered verbatim beside an unconditional
// Retry. The rules under test are safety rules: Retry must not be offered when
// the project database was invalidated (retrying re-runs the write that broke
// it), nor after a worker crash (the database's condition is unknown).

// Verbatim from the server's `_USER_MESSAGES` table — the title and the message
// are deliberately different texts, so a fixture that reuses the title as the
// message would test a rendering that cannot occur.
const DB_INVALIDATED_MESSAGE =
	"Project storage stopped safely while saving a step. Your project configuration and uploaded sources are unchanged. The project's derived data must be rebuilt.";
const WORKER_CRASH_MESSAGE =
	'The build stopped unexpectedly before it could report a result. Contact your operator.';

function failedStep(partial: Record<string, unknown> = {}) {
	return {
		task_id: 't1',
		node_ref: 'derived.sample_points.derive',
		incident_id: 'i1',
		error_code: 'unknown_error',
		error_subtype: null,
		severity: 'error',
		retryable: false,
		database_invalidated: false,
		user_message: 'Something went wrong.',
		technical_summary: 'RuntimeError: boom',
		from_run_root: false,
		...partial
	};
}

/** Route GETs for a failed run, with `/diagnostics` matched BEFORE `/runs/` —
 *  the diagnostics path contains `/runs/` too. */
function wireFailedRun(diagnostics: Record<string, unknown>, runError = 'boom') {
	get.mockImplementation((path: string) => {
		if (path.endsWith('/layers'))
			return Promise.resolve({
				data: manifest({
					data_state: 'failed',
					last_run: { run_id: 'r0', status: 'failed', error: runError }
				}),
				error: undefined
			});
		if (path.includes('/region'))
			return Promise.resolve({ data: { bbox: [0, 0, 1, 1] }, error: undefined });
		if (path.includes('/diagnostics'))
			return Promise.resolve({ data: diagnostics, error: undefined });
		return Promise.resolve({ data: undefined, error: undefined });
	});
}

function diagnostics(steps: Array<Record<string, unknown>>, root: unknown = null) {
	return {
		run_id: 'r0',
		run_available: true,
		run_status: 'failed',
		run_error: 'boom',
		root_incident: root,
		failed_steps: steps,
		incident_count: steps.length
	};
}

test('invalidated database → Rebuild offered, Retry hidden', async () => {
	wireFailedRun(
		diagnostics([
			failedStep({
				error_code: 'db_invalidated',
				severity: 'fatal',
				database_invalidated: true,
				user_message: DB_INVALIDATED_MESSAGE
			})
		])
	);
	const screen = render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText(DB_INVALIDATED_MESSAGE)).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: /rebuild project data/i })).toBeVisible();
	// THE safety rule: retrying re-runs the write that invalidated the database.
	expect(screen.container.textContent).not.toMatch(/retry/i);
});

test('rebuild is confirmed, and only then resets and re-applies', async () => {
	wireFailedRun(
		diagnostics([failedStep({ error_code: 'db_invalidated', database_invalidated: true })])
	);
	const screen = render(Harness, { client: new QueryClient() });

	await screen.getByRole('button', { name: /rebuild project data/i }).click();
	// Nothing destructive may happen on the first click.
	expect(post).not.toHaveBeenCalled();
	await expect.element(screen.getByText(/rebuild project data\?/i)).toBeInTheDocument();
	// The dialog must say what survives, or "rebuild" reads as "lose everything".
	await expect.element(screen.getByText(/configuration, saved snapshots/i)).toBeInTheDocument();

	await screen.getByRole('button', { name: /^rebuild$/i }).click();
	await expect
		.poll(() => post.mock.calls.map((c) => c[0]))
		.toContain('/api/v1/projects/{project_id}/reset');
});

test('worker crash → Retry hidden even though the database is fine', async () => {
	wireFailedRun(
		diagnostics([
			failedStep({
				error_code: 'worker_process_crash',
				database_invalidated: false,
				user_message: WORKER_CRASH_MESSAGE
			})
		])
	);
	const screen = render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText(WORKER_CRASH_MESSAGE)).toBeInTheDocument();
	// The process died before reporting, so the database's condition is UNKNOWN —
	// which is not the same as known-good, and equally not safe to retry into.
	expect(screen.container.textContent).not.toMatch(/retry/i);
	expect(screen.container.textContent).not.toMatch(/rebuild project data/i);
});

test('an ordinary loader failure keeps Retry', async () => {
	wireFailedRun(diagnostics([failedStep({ user_message: 'Could not reach the data source.' })]));
	const screen = render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText(/could not reach the data source/i)).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: /retry/i })).toBeVisible();
});

test('one shared cause is shown once, not repeated per step', async () => {
	wireFailedRun(
		diagnostics([
			failedStep({
				task_id: 't1',
				error_code: 'worker_process_crash',
				from_run_root: true,
				user_message: WORKER_CRASH_MESSAGE
			}),
			failedStep({
				task_id: 't2',
				node_ref: 'derived.gtfs.derive',
				error_code: 'worker_process_crash',
				from_run_root: true,
				user_message: WORKER_CRASH_MESSAGE
			})
		])
	);
	const screen = render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText(WORKER_CRASH_MESSAGE)).toBeInTheDocument();
	const occurrences = (screen.container.textContent?.split(WORKER_CRASH_MESSAGE).length ?? 1) - 1;
	expect(occurrences).toBe(1);
});

test('the raw exception is never rendered outside technical details', async () => {
	wireFailedRun(
		diagnostics([
			failedStep({
				technical_summary: 'FatalException: INTERNAL Error: Unsupported geometry type',
				database_invalidated: true,
				error_code: 'db_invalidated',
				user_message: DB_INVALIDATED_MESSAGE
			})
		])
	);
	const screen = render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText(DB_INVALIDATED_MESSAGE)).toBeInTheDocument();
	// Present in the collapsed disclosure, absent from the visible summary.
	const summary = screen.container.querySelector('ul')?.textContent ?? '';
	expect(summary).not.toMatch(/FatalException/);
	await expect.element(screen.getByText(/technical details/i)).toBeInTheDocument();
});

test('technical details carry the incident id and versions', async () => {
	wireFailedRun(
		diagnostics(
			[failedStep({ incident_id: 'inc-42', error_code: 'db_invalidated', severity: 'fatal' })],
			{
				id: 'inc-42',
				occurred_at: '2026-07-30T12:00:00Z',
				code_version: 'abc1234/1.0.0',
				runtime_versions: { duckdb: '1.5.5' },
				error_code: 'db_invalidated'
			}
		)
	);
	const screen = render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText(/inc-42/)).toBeInTheDocument();
	await expect.element(screen.getByText(/abc1234/)).toBeInTheDocument();
	await expect.element(screen.getByText(/1\.5\.5/)).toBeInTheDocument();
});

test('failed GTFS missing date points to public transport settings', async () => {
	const error =
		"UnresolvableConfigError: GTFS first source entry must declare 'representative_date' (YYYYMMDD) in params";
	wireFailedRun(
		diagnostics([
			failedStep({
				node_ref: 'derived.gtfs.derive',
				error_code: 'unresolvable_config',
				user_message: error,
				technical_summary: error
			})
		]),
		error
	);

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
