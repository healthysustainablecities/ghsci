import { expect, test, type Page } from '@playwright/test';
import {
	ARTIFACT_SCENARIOS,
	FIXTURE_PROJECT_ID,
	installArtifactFixture,
	unhandledEndpointsOf
} from './artifact-fixtures';

// The workflow bar is one layout. Starting, running and finishing a run change
// its words, colours and fills, never its size: it used to swap a one-row
// stepper (44 px) for a three-row strip (90 px) and a two-row green bar (66 px),
// so the map under it jumped three times every run. Measured with the real CSS.

/** Seconds from the run's start; a phase without them has not started or ended. */
type Phase = { key: string; status: string; seconds: number; start?: number; end?: number };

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
			tasks_total: 70,
			tasks_succeeded: phase.status === 'succeeded' ? 70 : 36,
			warning_count: 0,
			error: null,
			started_at: at(phase.start),
			completed_at: at(phase.end),
			expected_seconds: phase.seconds,
			in_run: true,
			freshness: phase.status === 'succeeded' ? 'current' : 'stale',
			tasks: []
		}))
	};
}

// Florence's run of 18 Oct: 19 s, 22 s and a 168 s report last time.
const RUNNING: Phase[] = [
	{ key: 'data_preparation', status: 'succeeded', seconds: 19, start: 0, end: 2 },
	{ key: 'indicator_computation', status: 'running', seconds: 22, start: 3 },
	{ key: 'report_generation', status: 'blocked', seconds: 168 }
];
const DONE: Phase[] = [
	{ key: 'data_preparation', status: 'succeeded', seconds: 19, start: 0, end: 2 },
	{ key: 'indicator_computation', status: 'succeeded', seconds: 22, start: 3, end: 18 },
	{ key: 'report_generation', status: 'succeeded', seconds: 168, start: 19, end: 88 }
];

async function shape(page: Page) {
	return page.getByTestId('workflow-status-bar').evaluate((bar) => {
		const segments = [...(bar.querySelector('[role="progressbar"]')?.children ?? [])];
		const widths = segments.map((segment) => segment.getBoundingClientRect().width);
		return {
			height: Math.round(bar.getBoundingClientRect().height),
			segments: segments.length,
			equal: Math.max(...widths) - Math.min(...widths) < 1,
			overflows: bar.scrollWidth > bar.clientWidth,
			clipped: [...bar.querySelectorAll('ol[aria-label="Workflow phases"] li > span')].some(
				(label) => label.scrollWidth > label.clientWidth
			)
		};
	});
}

for (const [width, height] of [
	[1280, 800],
	[375, 812]
] as const) {
	test(`the run bar keeps one layout from rest to run to finish (${width} px)`, async ({
		page
	}) => {
		await page.setViewportSize({ width, height });
		await installArtifactFixture(page, ARTIFACT_SCENARIOS.current);
		let state: ReturnType<typeof workflow> | null = null;
		const runStart = Date.now() - 20_000;
		await page.route('**/api/v1/projects/*/workflow-state', (route) =>
			route.fulfill({ json: state })
		);
		await page.route('**/api/v1/workflow-runs/*', (route) => route.fulfill({ json: state }));

		await page.goto(`/projects/${FIXTURE_PROJECT_ID}/analysis`);
		await expect(page.getByTestId('workflow-status-bar').getByText('Results ready')).toBeVisible();
		const rest = await shape(page);
		expect(rest).toEqual({
			height: rest.height,
			segments: 3,
			equal: true,
			overflows: false,
			clipped: false
		});

		state = workflow('running', runStart, RUNNING);
		await page.reload();
		await expect(page.getByTestId('run-announcer')).toHaveText('Computing indicators');
		expect(await shape(page)).toEqual(rest);

		state = workflow('succeeded', runStart, DONE);
		await expect(
			page.getByTestId('workflow-status-bar').getByText('Analysis complete')
		).toBeVisible();
		expect(await shape(page)).toEqual(rest);
		expect(unhandledEndpointsOf(page)).toEqual([]);
	});
}
