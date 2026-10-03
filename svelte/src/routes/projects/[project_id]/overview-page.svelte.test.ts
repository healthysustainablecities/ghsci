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
