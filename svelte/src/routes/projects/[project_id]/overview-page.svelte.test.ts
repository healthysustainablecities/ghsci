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

test('opening the overview issues nothing — the intent travels, it does not fire here', async () => {
	wireGet('missing');
	await render(Harness, { client: new QueryClient() });

	await expect
		.poll(() => post.mock.calls.filter((c) => String(c[0]).endsWith('/workflow-runs')).length)
		.toBe(0);
});

test('a re-run withholds the results during data preparation, then shows the previous ones', async () => {
	// While data preparation rebuilds the project's database the listing reports
	// nothing computed. Once it hands over, the page fetches the listing again and
	// the previous results return for the rest of the run, marked as being updated.
	let phase: 'preparing' | 'computing' = 'preparing';
	const comp = (status: string) => ({ status, run_id: null, reason_codes: [] });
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
	get.mockImplementation((path: string) => {
		if (path.endsWith('/analysis/state')) {
			return Promise.resolve({
				data: {
					project_id: 'p1',
					map_layers: comp(phase === 'preparing' ? 'running' : 'current'),
					indicators: comp('stale'),
					results: comp('stale'),
					overall_status: 'running',
					reasons: [],
					active_run_id: 'w1'
				},
				error: undefined
			});
		}
		if (path.endsWith('/workflow-state')) {
			return Promise.resolve({
				data: {
					workflow_run_id: 'w1',
					status: 'running',
					scope: 'required',
					target_phase: 'report_generation',
					phases: [
						workflowPhase('data_preparation', 100, phase === 'preparing' ? 'running' : 'succeeded'),
						workflowPhase(
							'indicator_computation',
							200,
							phase === 'preparing' ? 'blocked' : 'ready'
						),
						workflowPhase('report_generation', 300, 'blocked')
					]
				},
				error: undefined
			});
		}
		if (path === '/api/v1/projects/{project_id}/indicators') {
			const computed = phase === 'computing';
			return Promise.resolve({
				data: {
					items: [
						{
							slug: 'pop_conv',
							result_grain: 'region',
							computed,
							result_set_id: computed ? 'rs-conv' : null
						}
					]
				},
				error: undefined
			});
		}
		if (path === '/api/v1/catalog/metrics') {
			const grain = {
				grain: 'region',
				slug: 'pop_conv',
				label: 'Whole city',
				unit_label: '% with access',
				basis_note: ''
			};
			return Promise.resolve({
				data: {
					items: [
						{
							key: 'pop_conv',
							label: 'Access to a convenience store',
							summary: 'A convenience store within a 500 m walk.',
							unit_label: '% with access',
							topic: 'access',
							topic_label: 'Access to destinations',
							grains: [grain]
						}
					]
				},
				error: undefined
			});
		}
		if (path === '/api/v1/projects/{project_id}/city-summary') {
			return Promise.resolve({
				data: {
					computed_at: '2026-10-11T12:00:00Z',
					figures: [
						{ slug: 'pop_conv', value: 64.89, reference: { p25: 28.66, p50: 40.09, p75: 48.15 } }
					]
				},
				error: undefined
			});
		}
		return Promise.resolve({ data: { items: [] }, error: undefined });
	});
	const client = new QueryClient();
	const screen = await render(Harness, { client });

	await expect.element(screen.getByText('Being prepared')).toBeVisible();
	await expect
		.element(screen.getByText("The city's results come back here as soon as the data is prepared."))
		.toBeVisible();
	const listings = () =>
		get.mock.calls.filter((call) => call[0] === '/api/v1/projects/{project_id}/indicators').length;
	const before = listings();

	phase = 'computing';
	await client.invalidateQueries({ queryKey: ['project-workflow-state', 'p1'] });

	await expect.poll(listings).toBeGreaterThan(before);
	await expect.element(screen.getByText('Being updated')).toBeVisible();
	await expect.element(screen.getByText('64.9%')).toBeVisible();
	expect(screen.getByText('Being prepared').query()).toBeNull();
});
