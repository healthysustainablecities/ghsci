import { describe, expect, test } from 'vitest';
import type { WorkflowPhaseView } from '#lib/components/workflow/model.js';
import { isRunActive, runAffected, runOutcome, runStatus, type RunStatusInput } from './runStatus';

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
		...over
	};
}

describe('every state reads one headline, colour, icon and ask', () => {
	test.each<[string, Partial<RunStatusInput>, string, string, string | null, string | null]>([
		[
			'setup',
			{ phases: NEVER, action: RUN, setup: { label: 'Region', href: '/settings#region' } },
			'Setup incomplete',
			'attention',
			null,
			'Finish setup'
		],
		['never run', { phases: NEVER, action: RUN }, 'Not run yet', 'none', null, 'Run analysis'],
		[
			'out of date',
			{ phases: phases({ freshness: 'stale' }) },
			'Needs an update',
			'attention',
			null,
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
			{
				phases: phases({ status: 'failed', freshness: 'failed' }),
				lastStatus: 'failed',
				retry: true
			},
			"Last run didn't finish",
			'error',
			null,
			'Run again'
		],
		[
			'partly failed',
			{ phases: phases({ warningCount: 3 }), lastStatus: 'succeeded', retry: true },
			'Results incomplete',
			'attention',
			null,
			'Run again'
		],
		[
			'cancelled',
			{ phases: phases({ status: 'cancelled', freshness: 'stale' }), lastStatus: 'cancelled' },
			'Run cancelled',
			'none',
			null,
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
			'offline',
			null
		],
		[
			'up to date',
			{ action: { label: 'Re-run workflow', kind: 'run' } },
			'Up to date',
			'ok',
			null,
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

test('offline offers nothing and locks the panel’s commands', () => {
	const status = runStatus(
		input({ phases: RUNNING, running: true, action: CANCEL, notice: { kind: 'offline', text: '' } })
	);
	expect(status.ask).toBeNull();
	expect(status.canRerunPhase).toBe(false);
	expect(status.canCheckUpdates).toBe(false);
});

test('a phase again and newer data: only at rest, online, set up, after a run', () => {
	const done = phases({ completedAt: '2026-12-18T10:05:00Z' });
	const rest = runStatus(input({ phases: done }));
	expect(rest).toMatchObject({
		canRerunPhase: true,
		canCheckUpdates: true
	});
	expect(runStatus(input({})).canCheckUpdates).toBe(false);
	const setup = runStatus(
		input({ phases: done, setup: { label: 'Region', href: '/settings#region' } })
	);
	expect(setup).toMatchObject({ canRerunPhase: false, canCheckUpdates: false });
	const running = runStatus(input({ phases: RUNNING, running: true, action: CANCEL }));
	expect(running).toMatchObject({ canRerunPhase: false, canCheckUpdates: false });
});

describe('running again', () => {
	const failed = phases({ status: 'failed', freshness: 'failed' });
	const ask = (retry?: boolean) =>
		runStatus(input({ phases: failed, lastStatus: 'failed', retry })).ask;

	test('is offered once it may help, not where it would stop in the same way', () => {
		expect(ask(true)).toMatchObject({ kind: 'run', label: 'Run again' });
		expect(ask(false)).toBeNull();
		// The reasons are not read yet: nothing is offered that may be taken back.
		expect(ask(undefined)).toBeNull();
	});
});

describe('what the panel says first', () => {
	const at = (key: string, over: Partial<WorkflowPhaseView>) =>
		phases({}).map((phase) => (phase.key === key ? { ...phase, ...over } : phase));
	const lost = (key: string, kind = 'loader_execute') => ({
		key,
		label: key,
		status: 'failed',
		kind
	});
	const answer = (all: WorkflowPhaseView[], over: Partial<RunStatusInput> = {}) =>
		runStatus(input({ phases: all, ...over }));

	test('where a run stopped', () => {
		const stopped = { status: 'failed', freshness: 'failed' };
		expect(answer(at('data_preparation', stopped), { lastStatus: 'failed' }).answer).toBe(
			'Stopped while preparing data'
		);
		expect(answer(at('indicator_computation', stopped), { lastStatus: 'failed' }).answer).toBe(
			'Stopped while computing indicators'
		);
	});

	test('a report that failed leaves the results usable', () => {
		const phases = at('report_generation', { status: 'failed', freshness: 'failed' });
		const status = answer(phases, { lastStatus: 'failed', retry: true });
		expect(answer(phases, { lastStatus: 'failed', retry: false }).ask).toBeNull();
		expect(status).toMatchObject({
			condition: 'attention',
			headline: 'Report not made',
			answer: 'Up to date, but the report could not be made',
			ask: { kind: 'report', label: 'Make the report' }
		});
	});

	test('a finished run names what it left out', () => {
		const heat = at('data_preparation', {
			warningCount: 1,
			tasks: [lost('derived.landsat_hot_season.derive')]
		});
		expect(answer(heat).answer).toBe('Finished, but heat data is missing');
		const three = at('indicator_computation', {
			warningCount: 1,
			tasks: ['a', 'b', 'c'].map((key) => lost(key, 'indicator_compute'))
		});
		expect(answer(three).answer).toMatch(/3 indicators/);
	});

	test('an update that is due comes first, and what is missing beside it', () => {
		const status = answer(
			at('data_preparation', {
				freshness: 'stale',
				warningCount: 1,
				tasks: [lost('derived.landsat_hot_season.derive')]
			})
		);
		expect(status.headline).toBe('Needs an update');
		expect(status.also).toBe('Finished, but heat data is missing');
	});

	test('an earlier run says what it did, not how the project is today', () => {
		const old = at('indicator_computation', { freshness: 'stale' });
		expect(runOutcome('succeeded', old)).toEqual({ condition: 'ok', answer: 'Finished' });
		expect(runOutcome('cancelled', old).answer).toBe('Run cancelled');
	});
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

test('only a failed required download warns during preparation and keeps Cancel', () => {
	const task = {
		key: 'derived.gtfs.download',
		label: 'Transit timetable',
		requiredDownload: true,
		status: 'failed'
	};
	const preparation = {
		key: 'data_preparation',
		label: 'Prepare data',
		status: 'running',
		tasks: [task]
	};
	const view = (requiredDownload: boolean, stopping = false) =>
		runStatus(
			input({
				phases: [{ ...preparation, tasks: [{ ...task, requiredDownload }] }],
				running: true,
				action: { ...CANCEL, disabled: stopping }
			})
		);
	expect(view(true).headline).toContain('Transit timetable');
	expect(view(true).answer).toContain('Other steps');
	expect(view(true).ask?.kind).toBe('cancel');
	expect(view(true).canCheckUpdates).toBe(false);
	expect(view(false).headline).not.toContain('Transit timetable');
	expect(view(true, true).headline).not.toContain('Transit timetable');
});
