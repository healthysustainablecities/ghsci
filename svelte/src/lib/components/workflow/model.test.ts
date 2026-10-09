import { describe, expect, it } from 'vitest';

import {
	downloadAmount,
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
			'Not available'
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

	it('pads seconds and drops the hour field until there is one', () => {
		expect(formatElapsed(started, at(7))).toBe('0:07');
		expect(formatElapsed(started, at(272))).toBe('4:32');
		expect(formatElapsed(started, at(3600))).toBe('1:00:00');
		expect(formatElapsed(started, at(3849))).toBe('1:04:09');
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
		expect(runDuration({ startedAt }, now)).toBe('3:20');
		expect(runDuration({ startedAt, completedAt }, now)).toBe('1:05');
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
		expect(downloadAmount(half)).toBe('120 of 385 MB');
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
