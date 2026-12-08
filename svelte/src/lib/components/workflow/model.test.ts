import { describe, expect, it } from 'vitest';

import {
	blockStatus,
	downloadAmount,
	taskGroups,
	taskStatus,
	downloadInFlight,
	downloadPercent,
	formatElapsed,
	phaseState,
	runDuration,
	runTimes,
	showsDuration
} from './model';

// `phaseState` picks WHICH axis a row shows — the run status of an execution, or
// the freshness of an output — and then has to label from that same axis. Getting
// the two out of step is how a raw enum reaches the screen.
describe('phaseState picks one axis and labels from it', () => {
	it('shows freshness for a settled phase', () => {
		expect(phaseState({ status: 'succeeded', freshness: 'current' }).label).toBe('Up to date');
		expect(phaseState({ status: 'not_started', freshness: 'missing' }).label).toBe('Not run');
		expect(phaseState({ status: 'not_started', freshness: 'unavailable' }).label).toBe(
			'Unavailable'
		);
	});

	it('shows the run status while executing, or after it stopped', () => {
		expect(phaseState({ status: 'running', freshness: 'current' }).label).toBe('Running');
		expect(phaseState({ status: 'failed', freshness: 'current' }).label).toBe('Stopped');
		expect(phaseState({ status: 'cancelled', freshness: 'current' }).label).toBe('Cancelled');
	});

	// Regression: with no freshness the row falls back to `status`, which is a RUN
	// status — labelling it from the freshness table printed `not_started` verbatim.
	it('labels a freshness-less row from the run table, never the raw enum', () => {
		const state = phaseState({ status: 'not_started' });
		expect(state.label).toBe('Not started');
		expect(state.condition).toBe('none');
	});

	it('falls back to the raw value only for a status neither table knows', () => {
		expect(phaseState({ status: 'invented' }).label).toBe('invented');
	});
});

// The bar counts from a server timestamp, so the arithmetic has to survive the
// two things a server timestamp does that a locally-stamped one never would:
// arrive with a timezone offset, and occasionally sit in the client's future.
describe('formatElapsed', () => {
	const started = '2026-08-04T10:00:00+00:00';
	const at = (seconds: number) => Date.parse(started) + seconds * 1000;

	it('reads as seconds, then minutes and seconds, then hours and minutes', () => {
		expect(formatElapsed(started, at(7))).toBe('7s');
		expect(formatElapsed(started, at(272))).toBe('4m 32s');
		expect(formatElapsed(started, at(3600))).toBe('1h 0m');
		expect(formatElapsed(started, at(3849))).toBe('1h 4m');
	});

	// A UTC offset that got dropped would land here as a local-time reading — on
	// half the planet that is a negative duration, and a bar showing "-2:00:00"
	// is worse than a bar showing nothing.
	it('shows nothing for an absent, unparseable, or future start', () => {
		expect(formatElapsed(null, at(10))).toBeNull();
		expect(formatElapsed(undefined, at(10))).toBeNull();
		expect(formatElapsed('not a date', at(10))).toBeNull();
		expect(formatElapsed(started, at(-30))).toBeNull();
	});
});

// The inspector printed "Attempt 1" on every row and nothing about time. These
// two carry the replacement, for a task row and for the phase around it alike —
// and neither may change shape the moment the thing finishes: the same reading
// means "so far" or "took", per status.
describe('run timing', () => {
	const startedAt = '2026-08-04T10:00:00+00:00';
	const completedAt = '2026-08-04T10:01:05+00:00';
	const now = Date.parse('2026-08-04T10:03:20+00:00');

	it('counts up while running and freezes at the completion instant', () => {
		expect(runDuration({ startedAt }, now)).toBe('3m 20s');
		expect(runDuration({ startedAt, completedAt }, now)).toBe('1m 5s');
	});

	it('shows nothing for a run that never started, or an unusable end', () => {
		expect(runDuration({}, now)).toBeNull();
		expect(runDuration({ startedAt, completedAt: 'x' }, now)).toBeNull();
	});

	it('puts both wall-clock instants in the tooltip, and none when unstarted', () => {
		expect(runTimes({ startedAt, completedAt })).toMatch(/^Started .+ · Finished .+$/);
		expect(runTimes({ startedAt })).toMatch(/^Started /);
		expect(runTimes({})).toBeUndefined();
	});
});

// A phase keeps the timestamps of whatever ran last even after its output is
// invalidated, so the status bar was printing "Not available 2:08" — a runtime
// for a build that is no longer on disk.
describe('showsDuration suppresses a clock with nothing to have timed', () => {
	it('hides it when the row reports there is no output', () => {
		expect(showsDuration({ status: 'succeeded', freshness: 'unavailable' })).toBe(false);
		expect(showsDuration({ status: 'not_started', freshness: 'missing' })).toBe(false);
	});

	it('keeps it when the output exists, however stale', () => {
		expect(showsDuration({ status: 'succeeded', freshness: 'current' })).toBe(true);
		expect(showsDuration({ status: 'succeeded', freshness: 'stale' })).toBe(true);
		expect(showsDuration({ status: 'succeeded', freshness: 'incomplete' })).toBe(true);
	});

	// Both are facts about the run, not claims about an artefact: the live timer
	// while it works, and how long it got before it stopped.
	it('keeps it while executing, and after a run that failed or was cancelled', () => {
		expect(showsDuration({ status: 'running', freshness: 'unavailable' })).toBe(true);
		expect(showsDuration({ status: 'failed', freshness: 'unavailable' })).toBe(true);
		expect(showsDuration({ status: 'cancelled', freshness: 'missing' })).toBe(true);
	});

	it('keeps it for a row with no freshness at all', () => {
		expect(showsDuration({ status: 'succeeded' })).toBe(true);
	});
});

describe('a task download', () => {
	const half = { bytesDone: 120_400_000, bytesTotal: 384_857_630 };

	it('reads as megabytes of the whole, and a whole percent', () => {
		expect(downloadAmount(half)).toBe('120 / 385 MB');
		expect(downloadPercent(half)).toBe(31);
	});

	it('without a declared size says only what arrived', () => {
		const unsized = { bytesDone: 5_000_000, bytesTotal: null };
		expect(downloadAmount(unsized)).toBe('5 MB');
		expect(downloadPercent(unsized)).toBeNull();
	});

	it('shows while it is arriving, on a waiting step too', () => {
		expect(downloadInFlight({ status: 'running', download: half })).toBe(half);
		expect(downloadInFlight({ status: 'pending', download: half })).toBe(half);
	});

	it('stops showing once it has arrived or the step has settled', () => {
		const done = { bytesDone: 10, bytesTotal: 10 };
		expect(downloadInFlight({ status: 'running', download: done })).toBeNull();
		expect(downloadInFlight({ status: 'failed', download: half })).toBeNull();
		expect(downloadInFlight({ status: 'running' })).toBeNull();
	});
});

describe('a task row', () => {
	const now = Date.parse('2026-10-09T12:33:35+00:00');
	const at = (iso: string) => `2026-10-09T${iso}+00:00`;

	it('shows a download arriving as bytes and percent, with a bar', () => {
		const row = taskStatus(
			{
				status: 'running',
				startedAt: at('12:31:03'),
				download: { bytesDone: 40_000_000, bytesTotal: 625_011_207 }
			},
			now
		);
		expect(row).toEqual({ icon: 'download', text: '40 / 625 MB · 6%', percent: 6 });
	});

	it('names the source a queued step waits on', () => {
		expect(taskStatus({ status: 'pending', waitingOn: 'Population' }, now)).toEqual({
			icon: 'waiting',
			text: 'Waiting on Population'
		});
		expect(taskStatus({ status: 'pending' }, now)).toEqual({ icon: 'queued', text: 'Queued' });
	});

	it('keeps the size and the time of a finished download', () => {
		const row = taskStatus(
			{
				status: 'succeeded',
				startedAt: at('12:31:04'),
				completedAt: at('12:32:44'),
				bytesDownloaded: 625_011_207
			},
			now
		);
		expect(row).toEqual({ icon: 'done', text: '625 MB · 1m 40s' });
	});

	it('calls any step that found its result already here cached', () => {
		const cached = { icon: 'cached', text: 'Cached' };
		expect(taskStatus({ status: 'succeeded', reused: true }, now)).toEqual(cached);
		// a satellite layer found again takes seconds: still cached, not a time
		expect(
			taskStatus(
				{
					status: 'succeeded',
					reused: true,
					startedAt: at('12:33:30'),
					completedAt: at('12:33:33')
				},
				now
			)
		).toEqual(cached);
	});

	it('says Updated for a step whose pin moved', () => {
		// before the Cached rule: the step found its new copy in the cache
		expect(taskStatus({ status: 'succeeded', reused: true, pinMoved: true }, now)).toEqual({
			icon: 'done',
			text: 'Updated'
		});
	});

	it('gives every other finished step its time', () => {
		const row = taskStatus(
			{ status: 'succeeded', startedAt: at('12:33:09'), completedAt: at('12:33:34') },
			now
		);
		expect(row).toEqual({ icon: 'done', text: '25s' });
	});

	it('spins nothing and queues nothing once the phase has stopped', () => {
		// left marked as running when the phase stopped: its clock would count on
		const stale = { status: 'running', startedAt: at('11:29:00') };
		expect(taskStatus(stale, now)).toEqual({ icon: 'running', text: '1h 4m' });
		// stopped, not failed: the red cross stays the mark of the step that did
		expect(taskStatus(stale, now, true)).toEqual({ icon: 'cancelled', text: 'Stopped' });
		for (const status of ['pending', 'ready'])
			expect(taskStatus({ status, waitingOn: 'Population' }, now, true)).toEqual({
				icon: 'skipped',
				text: 'Not run'
			});
		// what did settle says what it said
		expect(taskStatus({ status: 'succeeded' }, now, true).icon).toBe('done');
		expect(taskStatus({ status: 'failed' }, now, true)).toEqual({
			icon: 'failed',
			text: 'Stopped'
		});
	});

	it('says of a skipped step what it says of one that never started', () => {
		expect(taskStatus({ status: 'skipped' }, now)).toEqual({ icon: 'skipped', text: 'Not run' });
	});
});

describe('the data-preparation list', () => {
	it('reads as two numbered stages: what is fetched, then what is built', () => {
		const tasks = [
			{ key: 'b', label: 'Map features', status: 'pending', group: 'build' as const },
			{ key: 'a', label: 'OpenStreetMap', status: 'running', group: 'get' as const },
			{ key: 'd', label: 'Sentinel-2 images, year', status: 'running', group: 'get' as const },
			{ key: 'c', label: 'Boundary', status: 'succeeded', group: 'get' as const }
		];
		expect(
			taskGroups(tasks).map((block) => [block.stage, block.title, block.tasks.map((t) => t.label)])
		).toEqual([
			[1, 'Get data', ['OpenStreetMap', 'Sentinel-2 images, year', 'Boundary']],
			[2, 'Build', ['Map features']]
		]);
	});

	it('keeps its number for a stage that stands alone', () => {
		const tasks = [{ key: 'b', label: 'Map features', status: 'pending', group: 'build' as const }];
		expect(taskGroups(tasks).map((block) => [block.stage, block.title])).toEqual([[2, 'Build']]);
	});

	it('keeps an ungrouped list (the indicators) as one untitled block', () => {
		const tasks = [{ key: 'x', label: 'Population density', status: 'running' }];
		expect(taskGroups(tasks)).toEqual([
			{ key: 'all', title: null, family: null, tasks, stage: null }
		]);
	});
});

describe('indicator steps by family', () => {
	const family = (name: string, rank: number) => ({
		family: name.toLowerCase(),
		label: name,
		icon: (() => null) as unknown as import('svelte').Component,
		rank
	});
	const access = family('Accessibility', 3);
	const population = family('Population', 0);
	const now = Date.parse('2026-10-09T12:40:00+00:00');
	const at = (iso: string) => `2026-10-09T${iso}+00:00`;

	it('groups by family in the Settings order', () => {
		const tasks = [
			{ key: 'a', label: 'Access to food', status: 'running', group: access },
			{ key: 'p', label: 'Population density', status: 'succeeded', group: population }
		];
		expect(taskGroups(tasks).map((block) => block.title)).toEqual(['Population', 'Accessibility']);
	});

	it('sums a family up as done with its span, running with its count, or queued', () => {
		const done = [
			{
				key: 'p1',
				label: 'x',
				status: 'succeeded',
				startedAt: at('12:30:00'),
				completedAt: at('12:30:10')
			},
			{
				key: 'p2',
				label: 'y',
				status: 'succeeded',
				startedAt: at('12:30:05'),
				completedAt: at('12:30:38')
			}
		];
		expect(blockStatus(done, now)).toEqual({ icon: 'done', text: '38s' });
		expect(
			blockStatus(
				[
					{ key: 'a', label: 'x', status: 'succeeded' },
					{ key: 'b', label: 'y', status: 'running' }
				],
				now
			)
		).toEqual({ icon: 'running', text: '1 of 2' });
		expect(blockStatus([{ key: 'a', label: 'x', status: 'pending' }], now)).toEqual({
			icon: 'queued',
			text: 'Queued'
		});
		expect(blockStatus([{ key: 'a', label: 'x', status: 'failed' }], now)).toEqual({
			icon: 'failed',
			text: 'Stopped'
		});
	});

	it('neither runs nor waits once the phase has stopped, as its rows do not', () => {
		const begun = [
			{ key: 'a', label: 'x', status: 'succeeded' },
			{ key: 'b', label: 'y', status: 'running' }
		];
		expect(blockStatus(begun, now, true)).toEqual({ icon: 'cancelled', text: 'Stopped' });
		const never = [{ key: 'a', label: 'x', status: 'pending' }];
		expect(blockStatus(never, now, true)).toEqual({ icon: 'skipped', text: 'Not run' });
		// one word for a family that was skipped, in a stopped phase or not
		expect(blockStatus([{ key: 'a', label: 'x', status: 'skipped' }], now)).toEqual({
			icon: 'skipped',
			text: 'Not run'
		});
		// what finished, finished; what failed, failed
		expect(blockStatus([{ key: 'a', label: 'x', status: 'succeeded' }], now, true).icon).toBe(
			'done'
		);
		expect(blockStatus([{ key: 'a', label: 'x', status: 'failed' }], now, true).icon).toBe(
			'failed'
		);
	});
});
