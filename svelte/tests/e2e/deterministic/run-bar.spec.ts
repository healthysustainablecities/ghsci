import { expect, test, type Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture,
	unhandledEndpointsOf
} from './artifact-fixtures';

// The map is one layout through a run. Starting, running and finishing change
// the run chip's words, colours and fill, never the map's box: the old workflow
// bar above it swapped a 44 px stepper for a 90 px strip and a 66 px bar, so the
// map jumped three times every run. Measured with the real CSS.

/** Seconds from the run's start; a phase without them has not started or ended. */
type Phase = { key: string; status: string; start?: number; end?: number };

function workflow(status: string, runStart: number, phases: Phase[]) {
	const at = (offset: number | undefined) =>
		offset === undefined ? null : new Date(runStart + offset * 1000).toISOString();
	return {
		workflow_run_id: 'run-bar',
		status,
		scope: 'through_descendants',
		target_phase: 'report_generation',
		error: null,
		waiting_reason: null,
		phases: phases.map((phase, index) => ({
			id: `phase-${phase.key}`,
			phase_key: phase.key,
			position: (index + 1) * 100,
			status: phase.status,
			steps_total: 70,
			steps_done: phase.status === 'succeeded' ? 70 : 36,
			warning_count: 0,
			error: null,
			started_at: at(phase.start),
			completed_at: at(phase.end),
			in_run: true,
			freshness: phase.status === 'succeeded' ? 'current' : 'stale',
			tasks: []
		}))
	};
}

// Florence's run of 18 Oct: 19 s, 22 s and a 168 s report last time.
const RUNNING: Phase[] = [
	{ key: 'data_preparation', status: 'succeeded', start: 0, end: 2 },
	{ key: 'indicator_computation', status: 'running', start: 3 },
	{ key: 'report_generation', status: 'blocked' }
];
const DONE: Phase[] = [
	{ key: 'data_preparation', status: 'succeeded', start: 0, end: 2 },
	{ key: 'indicator_computation', status: 'succeeded', start: 3, end: 18 },
	{ key: 'report_generation', status: 'succeeded', start: 19, end: 88 }
];

async function shape(page: Page) {
	const box = await page.locator('.maplibregl-map').boundingBox();
	return box && { x: Math.round(box.x), y: Math.round(box.y), width: Math.round(box.width) };
}

for (const [width, height] of [
	[1280, 800],
	[375, 812]
] as const) {
	test(`the map keeps one layout from rest to run to finish (${width} px)`, async ({ page }) => {
		await page.setViewportSize({ width, height });
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
		let state: ReturnType<typeof workflow> | null = null;
		const runStart = Date.now() - 20_000;
		await page.route('**/api/v1/projects/*/workflow-state', (route) =>
			route.fulfill({ json: state })
		);
		await page.route('**/api/v1/workflow-runs/*', (route) => route.fulfill({ json: state }));

		await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
		// The run's status: the top bar's chip, or on a phone the map pill's dot.
		const chip = page.getByRole('button', { name: /Show run status$/ });
		await expect(chip).toHaveAccessibleName('Results ready. Show run status');
		const rest = await shape(page);
		expect(rest).not.toBeNull();

		state = workflow('running', runStart, RUNNING);
		await page.reload();
		await expect(chip).toHaveAccessibleName(/^Computing indicators/);
		expect(await shape(page)).toEqual(rest);

		state = workflow('succeeded', runStart, DONE);
		await expect(chip).toHaveAccessibleName(/^Results ready/);
		expect(await shape(page)).toEqual(rest);
		expect(unhandledEndpointsOf(page)).toEqual([]);
	});
}

// The two commands a beta user presses, on the production build with the real
// API client: Run sends one start request, Cancel one cancel request for the
// run that is going.
async function runState(page: Page, sent: string[], initial: ReturnType<typeof workflow> | null) {
	let state = initial;
	await page.route('**/api/v1/projects/*/workflow-state', (route) =>
		route.fulfill({ json: state })
	);
	await page.route('**/api/v1/workflow-runs/*', (route) => route.fulfill({ json: state }));
	await page.route('**/api/v1/projects/*/workflow-runs', (route) => {
		const request = route.request();
		if (request.method() !== 'POST') return route.fallback();
		const keyed = !!request.headers()['idempotency-key'];
		sent.push(`start ${request.postDataJSON().start_phase} keyed=${keyed}`);
		state = workflow('running', Date.now(), RUNNING);
		return route.fulfill({ status: 201, json: { workflow_run_id: 'run-bar' } });
	});
	await page.route('**/api/v1/workflow-runs/*/cancel', (route) => {
		sent.push(`cancel ${new URL(route.request().url()).pathname}`);
		state = workflow('cancelled', Date.now(), RUNNING);
		return route.fulfill({ status: 202, json: {} });
	});
}

test('Run sends one start request', async ({ page }) => {
	await page.setViewportSize({ width: 1280, height: 800 });
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.prepared_only);
	const sent: string[] = [];
	await runState(page, sent, null);
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	await page.getByRole('button', { name: /Show run status$/ }).click();
	const status = page.getByRole('dialog', { name: 'Run status' });
	await status.getByRole('button', { name: 'Run indicator computation' }).click();
	await expect.poll(() => sent).toEqual(['start indicator_computation keyed=true']);
	await expect(page.getByRole('button', { name: /^Computing indicators/ })).toBeVisible();
	expect(unhandledEndpointsOf(page)).toEqual([]);
});

test('Cancel sends one cancel request for the run that is going', async ({ page }) => {
	await page.setViewportSize({ width: 1280, height: 800 });
	await installArtifactFixture(page, ARTIFACT_SCENARIOS.indicator_computation_running);
	const sent: string[] = [];
	await runState(page, sent, workflow('running', Date.now() - 20_000, RUNNING));
	await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
	const cancel = page.getByRole('button', { name: 'Cancel', exact: true });
	await cancel.click();
	await expect.poll(() => sent).toEqual(['cancel /api/v1/workflow-runs/run-bar/cancel']);
	await expect(cancel).toHaveCount(0);
	expect(unhandledEndpointsOf(page)).toEqual([]);
});
