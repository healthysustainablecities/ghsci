import { QueryClient } from '@tanstack/svelte-query';
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { page, userEvent } from 'vitest/browser';

const { get, success, pageState } = vi.hoisted(() => ({
	get: vi.fn(),
	success: vi.fn(),
	pageState: { url: new URL('http://localhost/projects/p1/data') }
}));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get } }));
vi.mock('$app/state', () => ({ page: pageState }));

vi.mock('svelte-sonner', () => ({ toast: { success } }));

import EditorQueryHarness from '#lib/test/EditorQueryHarness.svelte';
import { currentRun } from '#lib/workflow/currentRun.svelte.js';
import type { ProjectRun } from '#lib/workflow/projectRun.svelte.js';
import { runStatus, type RunStatusInput } from '#lib/workflow/runStatus.js';
import type { WorkflowPhaseView } from './model';
import RunPanel from './RunPanel.svelte';

const LABELS: Record<string, string> = {
	data_preparation: 'Prepare data',
	indicator_computation: 'Compute indicators',
	report_generation: 'Generate report'
};
const views = (over: Record<string, Partial<WorkflowPhaseView>> = {}): WorkflowPhaseView[] =>
	Object.entries(LABELS).map(([key, label]) => ({
		key,
		label,
		runId: `r-${key}`,
		status: 'succeeded',
		freshness: 'current',
		startedAt: '2026-12-18T10:00:00Z',
		completedAt: '2026-12-18T10:15:00Z',
		tasks: [{ key: `${key}.one`, label: `${label}: a step`, status: 'succeeded' }],
		action: { label: `Run ${label}` },
		...over[key]
	}));
const recorded = (id: string, status = 'succeeded', phaseStatus = status) => ({
	workflow_run_id: id,
	removable: id !== 'w2',
	status,
	scope: 'required',
	target_phase: 'report_generation',
	recompute_policy: 'if_changed',
	source_update_mode: 'use_available',
	phases: Object.keys(LABELS).map((phase_key) => ({
		id: `${id}-${phase_key}`,
		phase_key,
		status: phaseStatus,
		in_run: true,
		steps_total: 1,
		steps_done: 1,
		warning_count: 0,
		started_at: '2026-12-10T10:00:00Z',
		completed_at: '2026-12-10T10:20:00Z',
		tasks: []
	}))
});

const act = vi.fn();
const rerunPhase = vi.fn();
const getNewerData = vi.fn();
const removeEarlier = vi.fn();
function open(over: Partial<RunStatusInput> = {}, more: object = {}) {
	const input: RunStatusInput = {
		phases: views(),
		running: false,
		action: { label: 'Update analysis', kind: 'run' },
		setup: null,
		notice: null,
		lastStatus: 'succeeded',
		...over
	};
	const run = {
		projectId: 'p1',
		status: runStatus(input),
		phases: input.phases,
		running: input.running,
		notice: input.notice,
		setup: input.setup,
		latest: recorded('w2'),
		history: [recorded('w2'), recorded('w1', 'cancelled')],
		viewOfRun: () => views({ report_generation: { status: 'cancelled' } }),
		seen: null,
		changed: [],
		stuckPhase: null,
		rebuilding: false,
		act,
		rerunPhase,
		getNewerData,
		removeEarlier,
		...more
	};
	currentRun.panelOpen = true;
	return render(EditorQueryHarness, {
		props: {
			client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
			editor: RunPanel as never,
			props: { run: run as unknown as ProjectRun }
		}
	});
}
const heading = () => page.getByRole('heading', { level: 2 });

beforeEach(() => {
	vi.clearAllMocks();
	removeEarlier.mockResolvedValue(true);
	pageState.url.pathname = '/projects/p1/data';
	get.mockImplementation(async (path: string) =>
		path.endsWith('/diagnostics')
			? { data: { failed_steps: [], root_incident: null } }
			: { data: recorded('w1', 'cancelled') }
	);
	return page.viewport(1280, 800);
});

test('opens on the answer, with the three phases folded', async () => {
	await open();
	await expect.element(heading()).toHaveTextContent('Up to date');
	await expect.element(heading()).toHaveFocus();
	const phase = page.getByRole('button', { name: /^Compute indicators/ });
	await expect.element(phase).toHaveAttribute('aria-expanded', 'false');
	expect(page.getByText('Compute indicators: a step').query()).toBeNull();
	await phase.click();
	await expect.element(page.getByText('Compute indicators: a step')).toBeVisible();
});

test('a phase the latest run did not include says which day it is from', async () => {
	await open({
		phases: views({
			data_preparation: { inRun: false },
			indicator_computation: { inRun: false },
			report_generation: { inRun: true }
		})
	});
	const [prepare, , report] = page.getByRole('listitem').elements();
	expect(prepare.textContent).toContain('From an earlier run, Dec 18, 2026');
	expect(report.textContent).not.toContain('earlier run');
});

test('one phase is run again from its row; newer data is looked for at the foot', async () => {
	await open();
	await page.getByRole('button', { name: 'Run Compute indicators' }).click();
	expect(rerunPhase).toHaveBeenCalledWith('indicator_computation');
	await page.getByRole('button', { name: 'Get newer data and update' }).click();
	expect(getNewerData).toHaveBeenCalledOnce();
});

test('a phase that would stop in the same way is not offered again', async () => {
	await open(
		{ phases: views({ data_preparation: { status: 'failed' } }), lastStatus: 'failed' },
		{ stuckPhase: 'data_preparation' }
	);
	await expect.element(heading()).toHaveTextContent('Stopped while preparing data');
	await expect.element(page.getByRole('button', { name: 'Run Compute indicators' })).toBeVisible();
	expect(page.getByRole('button', { name: 'Run Prepare data' }).query()).toBeNull();
});

test('while it runs: what is running now, Cancel, and no other command', async () => {
	await open({
		running: true,
		action: { label: 'Cancel', kind: 'cancel' },
		phases: views({
			indicator_computation: {
				status: 'running',
				completedAt: null,
				tasks: [
					{ key: 'a', label: 'Population density', status: 'running' },
					{ key: 'b', label: 'Street density', status: 'pending' }
				]
			}
		})
	});
	await expect.element(heading()).toHaveTextContent('Computing indicators');
	await expect.element(page.getByText('Population density')).toBeVisible();
	await expect.element(page.getByText(/It goes on if you close this page\./)).toBeVisible();
	expect(page.getByText('Street density').query()).toBeNull();
	expect(page.getByRole('button', { name: 'Run Prepare data' }).query()).toBeNull();
	expect(page.getByRole('button', { name: 'Get newer data and update' }).query()).toBeNull();
	await page.getByRole('button', { name: 'Cancel run' }).click();
	expect(act).toHaveBeenCalledWith('cancel');
});

test('once cancelled or finished, nothing says that it goes on', async () => {
	const goesOn = () => page.getByText(/It goes on if you close this page\./).query();
	const cancelling = await open({
		running: true,
		action: { label: 'Cancelling…', kind: 'cancel', disabled: true },
		phases: views({ indicator_computation: { status: 'running', completedAt: null } })
	});
	await expect.element(heading()).toBeVisible();
	expect(goesOn()).toBeNull();
	await cancelling.unmount();
	await open();
	await expect.element(heading()).toBeVisible();
	expect(goesOn()).toBeNull();
});

test('says why the results are out of date and which ones are seen', async () => {
	await open(
		{ phases: views({ indicator_computation: { freshness: 'stale' } }) },
		{ changed: ['Settings changed', 'Updates: 1 indicator'], seen: 'You see those of 3 May.' }
	);
	for (const text of ['Settings changed', 'Updates: 1 indicator', 'You see those of 3 May.'])
		await expect.element(page.getByText(text)).toBeVisible();
});

test('an earlier run tells its own story, with nothing to press about it, and leads back', async () => {
	await open();
	const earlier = page.getByTestId('earlier-runs').getByRole('button');
	expect(earlier.elements()).toHaveLength(1);
	await earlier.click();
	await expect.element(heading()).toHaveTextContent('Run cancelled');
	await expect.element(heading()).toHaveFocus();
	await expect.element(page.getByRole('button', { name: /^Compute indicators/ })).toBeVisible();
	expect(page.getByRole('button', { name: /^Run / }).query()).toBeNull();
	expect(page.getByRole('button', { name: 'Get newer data and update' }).query()).toBeNull();
	await page.getByRole('button', { name: 'Latest run' }).click();
	await expect.element(heading()).toHaveTextContent('Up to date');
});

test('an earlier run is removed from inside it, once confirmed, and leads back', async () => {
	await open();
	await page.getByTestId('earlier-runs').getByRole('button').click();
	await page.getByRole('button', { name: 'Remove this run…' }).click();
	const dialog = page.getByRole('alertdialog', { name: 'Remove this run?' });
	await expect.element(dialog.getByText(/^Update · Dec 10.*cannot be undone\.$/)).toBeVisible();
	await dialog.getByRole('button', { name: 'Cancel' }).click();
	expect(removeEarlier).not.toHaveBeenCalled();
	await page.getByRole('button', { name: 'Remove this run…' }).click();
	await dialog.getByRole('button', { name: 'Remove' }).click();
	expect(removeEarlier).toHaveBeenCalledExactlyOnceWith('w1');
	await expect.element(heading()).toHaveTextContent('Up to date');
	await expect.element(heading()).toHaveFocus();
	expect(success).toHaveBeenCalledWith('Run removed');
});

test('a run that was not removed stays on screen', async () => {
	removeEarlier.mockResolvedValue(false);
	await open();
	await page.getByTestId('earlier-runs').getByRole('button').click();
	await page.getByRole('button', { name: 'Remove this run…' }).click();
	await page.getByRole('alertdialog').getByRole('button', { name: 'Remove' }).click();
	await expect.element(page.getByRole('button', { name: 'Remove this run…' })).toBeEnabled();
	await expect.element(heading()).toHaveTextContent('Run cancelled');
	expect(success).not.toHaveBeenCalled();
});

test('a run in use says so and stays when all are removed', async () => {
	const used = { ...recorded('w0'), removable: false };
	await open({}, { history: [recorded('w2'), recorded('w1', 'cancelled'), used] });
	await page.getByRole('button', { name: 'Remove all…' }).click();
	const dialog = page.getByRole('alertdialog', { name: 'Remove all earlier runs?' });
	await expect.element(dialog.getByText(/Runs in use stay\.$/)).toBeVisible();
	await dialog.getByRole('button', { name: 'Remove' }).click();
	expect(removeEarlier).toHaveBeenCalledExactlyOnceWith(undefined);
	await page.getByRole('button', { name: /in use/ }).click();
	await expect.element(page.getByText(/so it cannot be removed/)).toBeVisible();
	expect(page.getByRole('button', { name: 'Remove this run…' }).query()).toBeNull();
});

test('with nothing to remove, or on the Overview, it offers no removal', async () => {
	const screen = await open(
		{},
		{ history: [recorded('w2'), { ...recorded('w1'), removable: false }] }
	);
	await expect.element(page.getByRole('button', { name: 'Remove all…' })).toBeDisabled();
	await screen.unmount();
	pageState.url.pathname = '/projects/p1';
	await open();
	expect(page.getByRole('button', { name: 'Remove all…' }).query()).toBeNull();
	await page.getByTestId('earlier-runs').getByRole('button').click();
	await expect.element(heading()).toHaveTextContent('Run cancelled');
	expect(page.getByRole('button', { name: 'Remove this run…' }).query()).toBeNull();
});

test('on the Overview it explains the run and leads to Analysis, where the commands are', async () => {
	pageState.url.pathname = '/projects/p1';
	await open();
	await expect
		.element(page.getByRole('link', { name: 'Open Analysis' }))
		.toHaveAttribute('href', '/projects/p1/analysis');
	expect(page.getByRole('button', { name: /^Run / }).query()).toBeNull();
	expect(page.getByRole('button', { name: 'Get newer data and update' }).query()).toBeNull();
});

test('a run going can be cancelled from the Overview too', async () => {
	pageState.url.pathname = '/projects/p1';
	await open({ running: true, action: { label: 'Cancel', kind: 'cancel' } });
	await page.getByRole('button', { name: 'Cancel run' }).click();
	expect(act).toHaveBeenCalledExactlyOnceWith('cancel');
	await expect.element(page.getByRole('link', { name: 'Open Analysis' })).toBeVisible();
});

test('a run between two phases has not stopped', async () => {
	const waiting = recorded('w2', 'running');
	Object.assign(waiting.phases[1], { status: 'blocked', started_at: null, completed_at: null });
	Object.assign(waiting.phases[2], { status: 'blocked', started_at: null, completed_at: null });
	await open({ running: true }, { latest: waiting });
	await expect.element(heading()).toBeVisible();
	expect(page.getByText(/stopped after/).query()).toBeNull();
});

test('asked for again, it goes from an earlier run to the latest', async () => {
	await open();
	await page.getByTestId('earlier-runs').getByRole('button').click();
	await expect.element(heading()).toHaveTextContent('Run cancelled');
	currentRun.open();
	await expect.element(heading()).toHaveTextContent('Up to date');
});

test('offline: it says so and offers nothing', async () => {
	await open({ notice: { kind: 'offline', text: 'Lost contact with the server.' } });
	await expect.element(page.getByText('Lost contact with the server.')).toBeVisible();
	expect(page.getByRole('button', { name: /^Run / }).query()).toBeNull();
	expect(page.getByRole('button', { name: 'Get newer data and update' }).query()).toBeNull();
});

test('a run waiting for its turn draws no progress bar', async () => {
	await open({
		running: true,
		notice: { kind: 'capacity', text: '' },
		action: { label: 'Cancel', kind: 'cancel' }
	});
	await expect.element(heading()).toHaveTextContent('Waiting for a free slot');
	expect(document.querySelector('.h-1.overflow-hidden')).toBeNull();
});

test('Escape closes it', async () => {
	await open();
	await expect.element(heading()).toHaveFocus();
	await userEvent.keyboard('{Escape}');
	expect(currentRun.panelOpen).toBe(false);
});

test('phone: a sheet, with the action the top bar has no room for', async () => {
	await page.viewport(390, 800);
	await open({ phases: views({ indicator_computation: { freshness: 'stale' } }) });
	const sheet = page.getByRole('dialog', { name: 'Run details' });
	await sheet.getByRole('button', { name: 'Update analysis' }).click();
	expect(act).toHaveBeenCalledWith('run');
	await sheet.getByRole('button', { name: 'Close run details' }).click();
	expect(currentRun.panelOpen).toBe(false);
});
