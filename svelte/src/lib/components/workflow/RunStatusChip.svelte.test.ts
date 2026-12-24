import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';

import type { WorkflowPhaseView } from './model';
import type { RunStatusSource } from '#lib/workflow/runStatus.js';
import RunChipHarness from './RunChipHarness.svelte';

const NOW = Date.parse('2026-12-18T10:30:00Z');
beforeEach(() => page.viewport(1280, 800));

function phases(
	compute: Partial<WorkflowPhaseView>,
	rest: Partial<WorkflowPhaseView> = {}
): WorkflowPhaseView[] {
	const done = {
		status: 'succeeded',
		freshness: 'current',
		startedAt: '2026-12-18T10:00:00Z',
		completedAt: '2026-12-18T10:15:00Z'
	};
	return [
		{
			key: 'data_preparation',
			label: 'Prepare data',
			...done,
			action: { label: 'Run data preparation' },
			...rest
		},
		{
			key: 'indicator_computation',
			label: 'Compute indicators',
			...done,
			action: { label: 'Run indicator computation' },
			...compute
		},
		{
			key: 'report_generation',
			label: 'Generate report',
			...done,
			action: { label: 'Run report generation' },
			...rest
		}
	];
}

const RUN = { label: 'Run analysis', kind: 'run' } as const;
const UPDATE = { label: 'Update analysis', kind: 'run' } as const;
const CANCEL = { label: 'Cancel', kind: 'cancel' } as const;
const NOT_RUN = { status: 'not_started', freshness: 'missing' };
const RUNNING = phases(
	{
		status: 'running',
		freshness: 'missing',
		stepsTotal: 49,
		stepsDone: 12,
		completedAt: null
	},
	{}
);

function source(over: Partial<RunStatusSource> = {}): RunStatusSource {
	return {
		phases: phases({}),
		running: false,
		action: UPDATE,
		setup: null,
		notice: null,
		lastStatus: 'succeeded',
		now: NOW,
		affected: '',
		onOpenLog: () => {},
		...over
	};
}

const STATES: Record<string, Partial<RunStatusSource>> = {
	setup: {
		phases: phases(NOT_RUN, NOT_RUN),
		action: RUN,
		setup: { label: 'Region', href: '/settings#region' }
	},
	never: { phases: phases(NOT_RUN, NOT_RUN), action: RUN, lastStatus: null },
	stale: { phases: phases({ freshness: 'stale' }) },
	failed: {
		phases: phases({
			status: 'failed',
			tasks: [
				{
					key: 'indicator:pop',
					label: 'Population density',
					status: 'failed',
					error: 'Raster missing'
				}
			]
		}),
		lastStatus: 'failed'
	},
	partial: { phases: phases({ warningCount: 2 }) },
	cancelled: { lastStatus: 'cancelled', phases: phases({ status: 'cancelled' }) },
	running: { phases: RUNNING, running: true, action: CANCEL },
	ready: {},
	offline: {
		phases: RUNNING,
		running: true,
		action: CANCEL,
		notice: { kind: 'offline', text: 'Lost contact with the server.' }
	}
};

const chipButton = (screen: Awaited<ReturnType<typeof render>>) =>
	screen.getByRole('button', { name: /Show run status/ });

test.each([
	['setup', 'Finish setup'],
	['never', 'Run analysis'],
	['stale', 'Update analysis'],
	['failed', 'Run again'],
	['partial', 'Run again'],
	['cancelled', 'Update analysis'],
	['running', 'Cancel']
])('%s: the chip carries the state’s one action', async (state, label) => {
	const screen = await render(RunChipHarness, { source: source(STATES[state]) });
	const role = state === 'setup' ? 'link' : 'button';
	await expect.element(screen.getByRole(role, { name: label, exact: true })).toBeInTheDocument();
});

test.each(['ready', 'offline'])('%s: the chip asks for nothing', async (state) => {
	const screen = await render(RunChipHarness, { source: source(STATES[state]) });
	await expect.element(chipButton(screen)).toBeInTheDocument();
	expect(screen.container.querySelectorAll('button').length).toBe(1);
	expect(screen.container.querySelector('a')).toBeNull();
});

test('cancel is plain text after a divider, not a rounded button', async () => {
	const screen = await render(RunChipHarness, { source: source(STATES.running) });
	const cancel = screen.getByRole('button', { name: 'Cancel', exact: true });
	await expect.element(cancel).toHaveClass('border-l');
	expect(cancel.element().className).not.toContain('rounded-full');
});

test('setup’s action is a link to the first missing setting', async () => {
	const screen = await render(RunChipHarness, { source: source(STATES.setup) });
	await expect
		.element(screen.getByRole('link', { name: 'Finish setup' }))
		.toHaveAttribute('href', '/settings#region');
});

test('the summary lists one row per phase and does not repeat the headline', async () => {
	const screen = await render(RunChipHarness, { source: source(STATES.stale) });
	await chipButton(screen).click();
	const dialog = page.getByRole('dialog');
	await expect.element(dialog.getByText('Prepare data')).toBeInTheDocument();
	await expect.element(dialog.getByText('Compute indicators')).toBeInTheDocument();
	await expect.element(dialog.getByText('Generate report')).toBeInTheDocument();
	expect(dialog.getByText('Needs an update').query()).toBeNull();
});

test('up to date: Check for updates, Log and a ↻ per phase', async () => {
	const onPhaseAction = vi.fn();
	const onCheckForUpdates = vi.fn();
	const onOpenLog = vi.fn();
	const screen = await render(RunChipHarness, {
		source: source({ onPhaseAction, onCheckForUpdates, onOpenLog })
	});
	await chipButton(screen).click();
	const dialog = page.getByRole('dialog');
	await expect.element(dialog.getByText('15m 0s ago')).toBeInTheDocument();
	await dialog.getByRole('button', { name: 'Check for updates' }).click();
	expect(onCheckForUpdates).toHaveBeenCalledOnce();
	await dialog.getByRole('button', { name: 'Run indicator computation' }).click();
	expect(onPhaseAction).toHaveBeenCalledWith('indicator_computation');
	await dialog.getByRole('button', { name: 'Log' }).click();
	expect(onOpenLog).toHaveBeenCalledOnce();
});

test('running: the notify switch, no Check for updates', async () => {
	vi.stubGlobal('Notification', { permission: 'default', requestPermission: vi.fn() });
	try {
		const screen = await render(RunChipHarness, {
			source: source({ ...STATES.running, onCheckForUpdates: () => {} })
		});
		await chipButton(screen).click();
		const dialog = page.getByRole('dialog');
		await expect.element(dialog.getByText('Notify me when it finishes')).toBeInTheDocument();
		expect(dialog.getByRole('button', { name: 'Check for updates' }).query()).toBeNull();
	} finally {
		vi.unstubAllGlobals();
	}
});

test('offline: the notice first, no ↻ and no Check for updates', async () => {
	const screen = await render(RunChipHarness, {
		source: source({
			...STATES.offline,
			phases: phases({}),
			running: false,
			onPhaseAction: () => {},
			onCheckForUpdates: () => {}
		})
	});
	await chipButton(screen).click();
	const dialog = page.getByRole('dialog');
	const notice = dialog.getByText('Lost contact with the server.');
	await expect.element(notice).toBeInTheDocument();
	const content = dialog.element().textContent ?? '';
	expect(content.indexOf('Lost contact')).toBeLessThan(content.indexOf('Prepare data'));
	expect(dialog.getByRole('button', { name: 'Run indicator computation' }).query()).toBeNull();
	expect(dialog.getByRole('button', { name: 'Check for updates' }).query()).toBeNull();
});

test('failed: the failed step’s reason in the red box', async () => {
	const screen = await render(RunChipHarness, { source: source(STATES.failed) });
	await chipButton(screen).click();
	const reason = page.getByRole('dialog').getByText('Raster missing').element();
	const box = reason.closest('.text-destructive');
	expect(box?.textContent).toContain('Population density: Raster missing');
});

test('sheet: the state’s button is inside the sheet, full width', async () => {
	const screen = await render(RunChipHarness, { source: source(STATES.stale), variant: 'sheet' });
	expect(screen.getByRole('button', { name: 'Update analysis' }).query()).toBeNull();
	await chipButton(screen).click();
	const button = page.getByRole('dialog').getByRole('button', { name: 'Update analysis' });
	await expect.element(button).toHaveClass('w-full');
});

test('the live region carries the running headline', async () => {
	const screen = await render(RunChipHarness, { source: source(STATES.running) });
	await expect.element(screen.getByRole('status')).toHaveTextContent('Computing indicators');
});

test('a cancelled run is not announced as complete', async () => {
	const screen = await render(RunChipHarness, { source: source(STATES.running) });
	await expect.element(screen.getByRole('status')).toHaveTextContent('Computing indicators');
	await screen.rerender({ source: source(STATES.cancelled) });
	await expect.element(screen.getByRole('status')).toHaveTextContent('');
	expect(screen.getByRole('status').element().textContent).not.toContain('Analysis complete');
});

test('a run that succeeds is announced, and stays through a clock tick', async () => {
	const screen = await render(RunChipHarness, { source: source(STATES.running) });
	await expect.element(screen.getByRole('status')).toHaveTextContent('Computing indicators');
	await screen.rerender({ source: source(STATES.ready) });
	await expect.element(screen.getByRole('status')).toHaveTextContent('Analysis complete');
	await screen.rerender({ source: source({ ...STATES.ready, now: NOW + 1000 }) });
	await expect.element(screen.getByRole('status')).toHaveTextContent('Analysis complete');
});

test('setup offers no ↻ and no Check for updates', async () => {
	const screen = await render(RunChipHarness, {
		source: source({
			...STATES.setup,
			phases: phases({}),
			onPhaseAction: () => {},
			onCheckForUpdates: () => {}
		})
	});
	await chipButton(screen).click();
	const dialog = page.getByRole('dialog', { name: 'Run status' });
	await expect.element(dialog.getByText('Region is required')).toBeInTheDocument();
	expect(dialog.getByRole('button', { name: 'Run indicator computation' }).query()).toBeNull();
	expect(dialog.getByRole('button', { name: 'Check for updates' }).query()).toBeNull();
});

test('old step errors on an out-of-date run show the update line, not the red box', async () => {
	const task = { key: 't', label: 'Population density', status: 'failed', error: 'Old error' };
	const screen = await render(RunChipHarness, {
		source: source({
			phases: phases({ freshness: 'stale', tasks: [task] }),
			affected: 'Settings changed.'
		})
	});
	await chipButton(screen).click();
	const dialog = page.getByRole('dialog');
	await expect.element(dialog.getByText('Settings changed.')).toBeInTheDocument();
	expect(dialog.getByText('Old error').query()).toBeNull();
});

// Ported from the deleted WorkflowStatusBar: a run that ended before this chip
// saw it running (a project switch, a reload) is not celebrated.
test('the end of a run this chip did not watch is not announced', async () => {
	const screen = await render(RunChipHarness, { source: source(STATES.ready) });
	await expect.element(chipButton(screen)).toBeInTheDocument();
	expect(screen.getByRole('status').element().textContent).toBe('');
});

// The orchestrator writes `upstream task failed: [...]` on every step it skips
// after a failure; those are consequences, not reasons.
test('failed: the steps skipped after the failed one are not listed as reasons', async () => {
	const screen = await render(RunChipHarness, {
		source: source({
			lastStatus: 'failed',
			phases: phases({
				status: 'failed',
				tasks: [
					{ key: 'a', label: 'Boundary', status: 'failed', error: 'No polygon' },
					{
						key: 'b',
						label: 'Population grid',
						status: 'skipped',
						error: "upstream task failed: ['region']"
					},
					{
						key: 'c',
						label: 'Street network',
						status: 'skipped',
						error: "upstream task failed: ['osm']"
					}
				]
			})
		})
	});
	await chipButton(screen).click();
	const box = page
		.getByRole('dialog')
		.getByText('No polygon')
		.element()
		.closest('.text-destructive');
	expect(box?.textContent).toBe('Boundary: No polygon');
});
