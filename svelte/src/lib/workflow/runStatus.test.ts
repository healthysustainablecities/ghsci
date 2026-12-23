import { describe, expect, test } from 'vitest';
import type { WorkflowPhaseView } from '#lib/components/workflow/model.js';
import { isRunActive, runAffected, runStatus, type RunStatusInput } from './runStatus';

const NOW = Date.parse('2026-12-18T10:10:00Z');

function phases(
	compute: Partial<WorkflowPhaseView>,
	rest: Partial<WorkflowPhaseView> = { status: 'succeeded', freshness: 'current' }
): WorkflowPhaseView[] {
	return [
		{ key: 'data_preparation', label: '', status: 'succeeded', freshness: 'current', ...rest },
		{
			key: 'indicator_computation',
			label: '',
			status: 'succeeded',
			freshness: 'current',
			...compute
		},
		{ key: 'report_generation', label: '', status: 'succeeded', freshness: 'current', ...rest }
	];
}

const RUN = { label: 'Run analysis', kind: 'run' } as const;
const UPDATE = { label: 'Update analysis', kind: 'run' } as const;
const CANCEL = { label: 'Cancel', kind: 'cancel' } as const;
const NEVER = phases(
	{ status: 'not_started', freshness: 'missing' },
	{ status: 'not_started', freshness: 'missing' }
);
const RUNNING = phases(
	{
		status: 'running',
		freshness: 'missing',
		stepsTotal: 49,
		stepsDone: 12,
		startedAt: '2026-12-18T10:00:00Z'
	},
	{ status: 'succeeded', freshness: 'current' }
);

function input(over: Partial<RunStatusInput>): RunStatusInput {
	return {
		phases: phases({}),
		running: false,
		action: UPDATE,
		setup: null,
		notice: null,
		lastStatus: null,
		now: NOW,
		...over
	};
}

describe('every state reads one headline, colour, icon and ask', () => {
	test.each<[string, Partial<RunStatusInput>, string, string, string, string | null]>([
		[
			'setup',
			{ phases: NEVER, action: RUN, setup: { label: 'Region', href: '/settings#region' } },
			'Setup incomplete',
			'attention',
			'dot',
			'Finish setup'
		],
		['never run', { phases: NEVER, action: RUN }, 'Not run yet', 'none', 'dot', 'Run analysis'],
		[
			'out of date',
			{ phases: phases({ freshness: 'stale' }) },
			'Needs an update',
			'attention',
			'dot',
			'Update analysis'
		],
		[
			'queued',
			{
				phases: RUNNING,
				running: true,
				action: CANCEL,
				notice: { kind: 'capacity', text: 'The server is busy.' }
			},
			'Waiting for a free slot',
			'busy',
			'clock',
			'Cancel'
		],
		[
			'running',
			{ phases: RUNNING, running: true, action: CANCEL },
			'Computing indicators',
			'busy',
			'spinner',
			'Cancel'
		],
		[
			'failed',
			{ phases: phases({ status: 'failed', freshness: 'failed' }), lastStatus: 'failed' },
			"Last run didn't finish",
			'error',
			'dot',
			'Run again'
		],
		[
			'partly failed',
			{ phases: phases({ warningCount: 3 }), lastStatus: 'succeeded' },
			'Some indicators failed',
			'attention',
			'dot',
			'Run again'
		],
		[
			'cancelled',
			{ phases: phases({ status: 'cancelled', freshness: 'stale' }), lastStatus: 'cancelled' },
			'Run cancelled',
			'none',
			'dot',
			'Update analysis'
		],
		[
			'offline',
			{
				phases: RUNNING,
				running: true,
				action: CANCEL,
				notice: { kind: 'offline', text: 'Lost contact with the server.' }
			},
			'Reconnecting…',
			'none',
			'spinner',
			null
		],
		[
			'up to date',
			{ action: { label: 'Re-run workflow', kind: 'run' } },
			'Results ready',
			'ok',
			'dot',
			null
		]
	])('%s', (_, over, headline, condition, icon, ask) => {
		const status = runStatus(input(over));
		expect({
			headline: status.headline,
			condition: status.condition,
			icon: status.icon,
			ask: status.ask?.label ?? null
		}).toEqual({ headline, condition, icon, ask });
	});
});

describe('only the report is out of date', () => {
	const RERUN = { label: 'Re-run workflow', kind: 'run' } as const;
	const reportStale = (rest: Partial<WorkflowPhaseView> = {}) =>
		phases({}).map((phase) =>
			phase.key === 'report_generation' ? { ...phase, freshness: 'stale' } : { ...phase, ...rest }
		);

	test('it says so, and offers the report alone', () => {
		const status = runStatus(input({ phases: reportStale(), action: RERUN }));
		expect(status.headline).toBe('Report out of date');
		expect(status.condition).toBe('attention');
		expect(status.ask).toEqual({ label: 'Update report', kind: 'report' });
	});

	test('its button waits while a run is being started, and is absent where none can be', () => {
		const starting = { ...RERUN, disabled: true };
		expect(runStatus(input({ phases: reportStale(), action: starting })).ask).toMatchObject({
			kind: 'report',
			disabled: true
		});
		expect(runStatus(input({ phases: reportStale(), action: null })).ask).toBeNull();
	});

	test('an earlier step out of date or missing keeps the whole run', () => {
		for (const freshness of ['stale', 'missing']) {
			const status = runStatus(input({ phases: reportStale({ freshness }) }));
			expect(status.headline).toBe('Needs an update');
			expect(status.ask).toEqual(UPDATE);
		}
	});
});

test('setup links to the first missing setting', () => {
	const status = runStatus(input({ setup: { label: 'Region', href: '/settings#region' } }));
	expect(status.ask).toEqual({ label: 'Finish setup', kind: 'link', href: '/settings#region' });
});

test('a run going keeps its chip when setup becomes incomplete', () => {
	const status = runStatus(
		input({
			phases: RUNNING,
			running: true,
			action: CANCEL,
			setup: { label: 'Region', href: '/settings#region' }
		})
	);
	expect(status.ask).toEqual(CANCEL);
	expect(status.detail).toContain('12 of 49');
	expect(status.announce).not.toBe('');
});

test('running says its step count and percent', () => {
	const status = runStatus(input({ phases: RUNNING, running: true, action: CANCEL }));
	expect(status.detail).toContain('12 of 49');
	expect(status.percent).not.toBeNull();
	expect(status.track).toHaveLength(3);
});

test('queued has no step count', () => {
	const status = runStatus(
		input({
			phases: RUNNING,
			running: true,
			action: CANCEL,
			notice: { kind: 'capacity', text: 'busy' }
		})
	);
	expect(status.detail).toBeNull();
});

test('offline offers nothing and locks the summary actions', () => {
	const status = runStatus(
		input({ phases: RUNNING, running: true, action: CANCEL, notice: { kind: 'offline', text: '' } })
	);
	expect(status.ask).toBeNull();
	expect(status.canRerunPhase).toBe(false);
	expect(status.canCheckUpdates).toBe(false);
});

test('↻ and Check for updates: only at rest, online, set up, after a run', () => {
	const done = phases({ completedAt: '2026-12-18T10:05:00Z' });
	const rest = runStatus(input({ phases: done }));
	expect(rest).toMatchObject({
		canRerunPhase: true,
		canCheckUpdates: true,
		lastRunAt: Date.parse('2026-12-18T10:05:00Z')
	});
	expect(runStatus(input({})).canCheckUpdates).toBe(false);
	const setup = runStatus(
		input({ phases: done, setup: { label: 'Region', href: '/settings#region' } })
	);
	expect(setup).toMatchObject({ canRerunPhase: false, canCheckUpdates: false });
	const running = runStatus(input({ phases: RUNNING, running: true, action: CANCEL }));
	expect(running).toMatchObject({ canRerunPhase: false, canCheckUpdates: false });
});

test('the red box: failed steps only when failed or partly failed', () => {
	const task = { key: 't', label: 'Population density', status: 'failed', error: 'Raster missing' };
	expect(runStatus(input({ phases: phases({ status: 'failed', tasks: [task] }) })).reasons).toEqual(
		['Population density: Raster missing']
	);
	expect(runStatus(input({ phases: phases({ warningCount: 1, tasks: [task] }) })).reasons).toEqual([
		'Population density: Raster missing'
	]);
	expect(
		runStatus(input({ phases: phases({ status: 'failed', label: 'Compute', error: null }) }))
			.reasons
	).toEqual(['Compute stopped.']);
	// Old task errors on a phase now merely out of date are not the state's reason.
	expect(
		runStatus(input({ phases: phases({ freshness: 'stale', tasks: [task] }) })).reasons
	).toEqual([]);
});

test('only a running run is announced', () => {
	const running = runStatus(input({ phases: RUNNING, running: true, action: CANCEL }));
	expect(running.announce).toBe(running.headline);
	expect(runStatus(input({})).announce).toBe('');
});

describe('run rules shared by the Analysis controller and the global source', () => {
	const component = (status: string, affected: unknown[] = []) => ({ status, affected });
	const analysis = (overall: string, indicatorsAffected: unknown[] = []) =>
		({
			map_layers: component('current'),
			indicators: component('stale', indicatorsAffected),
			reports: component('current'),
			overall_status: overall
		}) as unknown as Parameters<typeof runAffected>[0];
	const workflow = (status: string) =>
		({ workflow_run_id: 'wf', status }) as unknown as Parameters<typeof isRunActive>[1];

	test('a run is active while the analysis says running or the workflow has not ended', () => {
		expect(isRunActive(analysis('running'), null)).toBe(true);
		expect(isRunActive(analysis('stale'), workflow('running'))).toBe(true);
		expect(isRunActive(analysis('stale'), workflow('pending'))).toBe(true);
		expect(isRunActive(analysis('current'), workflow('succeeded'))).toBe(false);
		expect(isRunActive(undefined, null)).toBe(false);
	});

	test('the affected line reads every component of the analysis', () => {
		const nodes = [
			{ node: 'indicator:a', kind: 'indicator', status: 'will_update', reason_codes: [] }
		];
		expect(runAffected(analysis('stale', nodes))).toMatch(/1 indicator/);
		expect(runAffected(undefined)).toBe('');
	});
});

// Ported from the deleted WorkflowStatusBar: what the summary's phase rows and
// the chip say, now that both read this one function.
describe('phase words, durations and the running run (from the old status bar)', () => {
	const cell = (over: Partial<WorkflowPhaseView>) =>
		runStatus(input({ phases: phases(over) })).track[1];

	test('a settled phase reports its output, not its run', () => {
		expect(cell({}).status).toBe('Up to date');
		expect(cell({ freshness: 'stale' }).status).toBe('Out of date');
	});

	test('a stopped run outranks the freshness verdict', () => {
		expect(cell({ status: 'failed', freshness: 'current' }).status).toBe('Stopped');
	});

	test('a settled phase reports how long it took', () => {
		expect(
			cell({ startedAt: '2026-08-04T10:00:00+00:00', completedAt: '2026-08-04T10:04:32+00:00' })
				.meta
		).toBe('4m 32s');
	});

	test('a phase with no server start instant shows no timer', () => {
		expect(cell({}).meta).not.toMatch(/\d+s$/);
	});

	// London, 9 min 41 s into the run of 16 Oct 2026.
	const START = NOW - 581_000;
	const london: WorkflowPhaseView[] = [
		{
			key: 'data_preparation',
			label: 'Prepare data',
			status: 'succeeded',
			freshness: 'current',
			startedAt: new Date(START + 1_000).toISOString(),
			completedAt: new Date(START + 444_000).toISOString(),
			inRun: true
		},
		{
			key: 'indicator_computation',
			label: 'Compute indicators',
			status: 'running',
			freshness: 'stale',
			stepsTotal: 58,
			stepsDone: 11,
			startedAt: new Date(START + 447_000).toISOString(),
			inRun: true
		},
		{
			key: 'report_generation',
			label: 'Generate report',
			status: 'blocked',
			freshness: 'stale',
			inRun: true
		}
	];

	test('the line, the percent and the count are one number, and no time is predicted', () => {
		const status = runStatus(input({ phases: london, running: true, action: CANCEL }));
		// (1 + 11/58 + 0) ÷ 3: the phases are equal shares.
		expect(status.percent).toBe(40);
		expect(status.detail).toBe('11 of 58 done');
		expect(JSON.stringify(status)).not.toMatch(/left|finishing|estimate/i);
	});

	test('once its steps are done a phase says it is publishing, short of full', () => {
		const done = london
			.slice(0, 2)
			.map((phase) => (phase.status === 'running' ? { ...phase, stepsDone: 58 } : phase));
		const status = runStatus(input({ phases: done, running: true, action: CANCEL }));
		expect(status.detail).toBe('Publishing results');
		expect(status.percent).toBe(99);
	});

	test('a run being cancelled says so', () => {
		const cancelling = london.map((phase) =>
			phase.status === 'running' ? { ...phase, status: 'cancelling' } : phase
		);
		const status = runStatus(
			input({
				phases: cancelling,
				running: true,
				action: { label: 'Cancelling…', kind: 'cancel', disabled: true }
			})
		);
		expect(status.headline).toBe('Cancelling the run');
		expect(status.announce).toBe('Cancelling the run');
		expect(status.ask).toMatchObject({ disabled: true });
	});
});
