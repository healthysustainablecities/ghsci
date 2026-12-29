import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

const { goto, pageState, toast } = vi.hoisted(() => ({
	goto: vi.fn(),
	pageState: { url: { pathname: '/projects/p1/settings/project' } },
	toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn() }
}));
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$app/state', () => ({ page: pageState }));
vi.mock('svelte-sonner', () => ({ toast }));
// The project store saves a changed config through the API; a real request
// would 401 and send the test frame to /login.
vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn(async () => ({ data: undefined, error: undefined })),
		PUT: vi.fn(async () => ({ error: undefined, response: { status: 200 } }))
	}
}));

import RunSignals from './RunSignals.svelte';
import type { WorkflowState } from '#lib/api/workflow.js';
import { currentRun } from '#lib/workflow/currentRun.svelte.js';
import { getLocale, overwriteGetLocale } from '#lib/paraglide/runtime.js';
import { projectStore } from '#lib/stores/project.svelte.js';
import { workflowActivity } from '#lib/workflow/activity.svelte.js';

// London, 9 min 41 s into its run.
const NOW = Date.parse('2026-10-16T22:15:31Z');
const at = (seconds: number) => new Date(NOW + seconds * 1000).toISOString();
function phase(
	key: string,
	status: string,
	start: number | null,
	end: number | null,
	done = 0,
	total = 0
) {
	return {
		id: key,
		phase_key: key,
		position: 0,
		status,
		steps_total: total,
		steps_done: done,
		warning_count: 0,
		error: null,
		started_at: start === null ? null : at(start),
		completed_at: end === null ? null : at(end),
		in_run: true,
		freshness: 'stale',
		tasks: []
	};
}
function run(status: string, phases: ReturnType<typeof phase>[]): WorkflowState {
	return {
		workflow_run_id: 'wf1',
		status,
		scope: 'required',
		recompute_policy: 'if_changed',
		source_update_mode: 'use_available',
		target_phase: 'report_generation',
		error: null,
		phases
	} as WorkflowState;
}
const RUNNING = run('running', [
	phase('data_preparation', 'succeeded', -580, -137, 11, 11),
	phase('indicator_computation', 'running', -134, null, 29, 58),
	phase('report_generation', 'blocked', null, null, 0, 1)
]);
const DONE = run('succeeded', [
	phase('data_preparation', 'succeeded', -580, -137, 11, 11),
	phase('indicator_computation', 'succeeded', -134, 250, 58, 58),
	phase('report_generation', 'succeeded', 251, 640, 1, 1)
]);

let hidden = false;
const icon = () => document.querySelector<HTMLLinkElement>('link[rel="icon"]')!.href;
beforeEach(() => {
	Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
	hidden = false;
	vi.setSystemTime(NOW);
	document.title = 'Settings — GHSCI';
	if (!document.querySelector('link[rel="icon"]')) {
		const link = document.createElement('link');
		link.rel = 'icon';
		link.href = '/favicon.svg';
		document.head.append(link);
	}
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'London' };
	workflowActivity.state = null;
	currentRun.current = null;
	currentRun.panelOpen = false;
	pageState.url.pathname = '/projects/p1/settings/project';
	toast.success.mockReset();
	toast.error.mockReset();
	toast.warning.mockReset();
});
afterEach(() => vi.useRealTimers());

test('a run in flight puts its phase and count in the tab title and draws it in the tab icon', async () => {
	render(RunSignals);
	workflowActivity.state = RUNNING;
	await expect.poll(() => document.title).toBe('Computing indicators, 29 of 58 · Settings — GHSCI');
	expect(icon()).toMatch(/^data:image\/svg\+xml,/);

	// Cancelled: someone's choice, nothing to tell. The tab returns to itself.
	workflowActivity.state = { ...RUNNING, status: 'cancelled' };
	await expect.poll(() => document.title).toBe('Settings — GHSCI');
	expect(icon()).toMatch(/\/favicon\.svg$/);
	expect(toast.success).not.toHaveBeenCalled();
});

test('the tab title names the phase and its count, never a percent', async () => {
	document.title = 'Las Palmas de Gran Canaria — GHSCI';
	render(RunSignals);
	const report = (done: number) =>
		run('running', [
			phase('data_preparation', 'succeeded', -580, -137, 11, 11),
			phase('indicator_computation', 'succeeded', -134, -1, 58, 58),
			phase('report_generation', 'running', 0, null, done, 3)
		]);
	workflowActivity.state = report(0);
	await expect
		.poll(() => document.title)
		.toBe('Generating report, 0 of 3 · Las Palmas de Gran Canaria — GHSCI');
	// Every step done, results still publishing: no count left to give.
	workflowActivity.state = report(3);
	await expect
		.poll(() => document.title)
		.toBe('Generating report · Las Palmas de Gran Canaria — GHSCI');
	workflowActivity.state = { ...report(1), status: 'cancelling' };
	await expect
		.poll(() => document.title)
		.toBe('Cancelling the run · Las Palmas de Gran Canaria — GHSCI');
	workflowActivity.state = { ...report(1), waiting_reason: 'No free slot' };
	await expect
		.poll(() => document.title)
		.toBe('Waiting for a free slot · Las Palmas de Gran Canaria — GHSCI');
});

test('a run that ends in a hidden tab keeps a tick in the title and says so on return', async () => {
	render(RunSignals);
	workflowActivity.state = RUNNING;
	await expect.poll(() => document.title).toBe('Computing indicators, 29 of 58 · Settings — GHSCI');

	hidden = true;
	workflowActivity.state = DONE;
	await expect.poll(() => document.title).toBe('✓ Settings — GHSCI');
	expect(toast.success).not.toHaveBeenCalled();

	hidden = false;
	document.dispatchEvent(new Event('visibilitychange'));
	await expect.poll(() => toast.success.mock.calls.length).toBe(1);
	expect(toast.success.mock.calls[0][0]).toBe(
		'While you were away, the analysis finished in 20m 20s.'
	);
	await expect.poll(() => document.title).toBe('Settings — GHSCI');
});

test('a run that left something out is not told as complete', async () => {
	render(RunSignals);
	workflowActivity.state = RUNNING;
	await expect.poll(() => document.title).toBe('Computing indicators, 29 of 58 · Settings — GHSCI');
	const [first, ...rest] = DONE.phases!;
	workflowActivity.state = { ...DONE, phases: [{ ...first, warning_count: 1 }, ...rest] };
	await expect.poll(() => toast.warning.mock.calls.length).toBe(1);
	expect(toast.warning.mock.calls[0][0]).toBe('Results incomplete');
	expect(toast.success).not.toHaveBeenCalled();
});

test('a watched run that ends well toasts "Run complete" with a way to its details', async () => {
	render(RunSignals);
	workflowActivity.state = RUNNING;
	await expect.poll(() => document.title).toBe('Computing indicators, 29 of 58 · Settings — GHSCI');
	workflowActivity.state = DONE;
	await expect.poll(() => toast.success.mock.calls.length).toBe(1);
	const [text, options] = toast.success.mock.calls[0];
	expect(text).toBe('Run complete · Results are up to date');
	expect(options.action.label).toBe('Run details');
	options.action.onClick();
	expect(goto).toHaveBeenCalledWith('/projects/p1/analysis?panel=workflow');
});

test('a run that stops says so in a toast', async () => {
	render(RunSignals);
	workflowActivity.state = RUNNING;
	await expect.poll(() => document.title).toBe('Computing indicators, 29 of 58 · Settings — GHSCI');
	workflowActivity.state = { ...DONE, status: 'failed' };
	await expect.poll(() => toast.error.mock.calls.length).toBe(1);
	expect(toast.error.mock.calls[0][0]).toBe('The analysis stopped.');
	// "See why" opens the run's details: outside the project's pages, with the Analysis page.
	toast.error.mock.calls[0][1].action.onClick();
	expect(goto).toHaveBeenCalledWith('/projects/p1/analysis?panel=workflow');
});

test('on a project page, the toast opens the run panel there', async () => {
	currentRun.current = {} as NonNullable<typeof currentRun.current>;
	goto.mockReset();
	render(RunSignals);
	workflowActivity.state = RUNNING;
	await expect.poll(() => document.title).toBe('Computing indicators, 29 of 58 · Settings — GHSCI');
	workflowActivity.state = { ...DONE, status: 'failed' };
	await expect.poll(() => toast.error.mock.calls.length).toBe(1);
	toast.error.mock.calls[0][1].action.onClick();
	expect(currentRun.panelOpen).toBe(true);
	expect(goto).not.toHaveBeenCalled();
});

test('while the run panel is open, it says how the run ended, not a toast', async () => {
	currentRun.current = {} as NonNullable<typeof currentRun.current>;
	currentRun.panelOpen = true;
	render(RunSignals);
	workflowActivity.state = RUNNING;
	await expect.poll(() => document.title).toBe('Computing indicators, 29 of 58 · Settings — GHSCI');
	workflowActivity.state = DONE;
	await expect.poll(() => document.title).toBe('Settings — GHSCI');
	expect(toast.success).not.toHaveBeenCalled();
});

test('the tab title keeps one prefix while it ticks, in any language', async () => {
	// Before its phases are listed, the title says the run is going in words;
	// Spanish puts a space inside the parentheses ("(En curso) ").
	const locale = getLocale;
	overwriteGetLocale(() => 'es');
	try {
		render(RunSignals);
		workflowActivity.state = { ...RUNNING, phases: [] };
		await expect.poll(() => document.title).toBe('(En curso) Settings — GHSCI');
		await new Promise((resolve) => setTimeout(resolve, 2500));
		expect(document.title).toBe('(En curso) Settings — GHSCI');
	} finally {
		overwriteGetLocale(locale);
	}
});
