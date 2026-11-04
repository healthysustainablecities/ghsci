import { describe, expect, test } from 'vitest';
import { HOLD, runProgress, type CountedPhase } from './progress';

const STARTED = '2026-11-03T10:00:00Z';

function phase(key: string, status: string, done = 0, total = 0): CountedPhase {
	const started = status === 'running' || status === 'failed' || status === 'succeeded';
	return {
		key,
		status,
		tasksSucceeded: done,
		tasksTotal: total,
		startedAt: started ? STARTED : null,
		inRun: true
	};
}

const DATA = 'data_preparation';
const INDICATORS = 'indicator_computation';
const REPORT = 'report_generation';

describe('runProgress', () => {
	test('a phase fills by the share of its steps finished', () => {
		const { segments } = runProgress([phase(DATA, 'running', 5, 11)]);
		expect(segments[0]).toEqual({ key: DATA, fill: 5 / 11, state: 'running' });
	});

	test('the run is the average of its phases, the equal cells the bar draws', () => {
		const progress = runProgress([
			phase(DATA, 'succeeded', 11, 11),
			phase(INDICATORS, 'running', 58, 117),
			phase(REPORT, 'blocked', 0, 1)
		]);
		expect(progress.segments.map((s) => s.state)).toEqual(['done', 'running', 'queued']);
		expect(progress.fraction).toBeCloseTo((1 + 58 / 117 + 0) / 3, 10);
	});

	test('the figure follows the steps of a whole run, and never falls', () => {
		// What the time model could not do: Chivasso read 2 % with 11 of 11 steps
		// done, and Mexico City 95 % of a phase with 13 of 70.
		let previous = 0;
		for (let done = 0; done <= 70; done += 1) {
			const { segments, fraction } = runProgress([
				phase(DATA, 'succeeded', 11, 11),
				phase(INDICATORS, 'running', done, 70),
				phase(REPORT, 'blocked', 0, 1)
			]);
			expect(segments[1].fill).toBeCloseTo(Math.min(done / 70, HOLD), 10);
			expect(fraction!).toBeGreaterThanOrEqual(previous);
			previous = fraction!;
		}
	});

	test('every step finished, results still publishing: held short of full', () => {
		const { segments } = runProgress([phase(INDICATORS, 'running', 117, 117)]);
		expect(segments[0]).toMatchObject({ state: 'running', fill: HOLD });
	});

	test('the run is held too, where the average of its cells would round to 100 %', () => {
		const { fraction } = runProgress([
			phase(DATA, 'succeeded', 11, 11),
			phase(INDICATORS, 'running', 117, 117)
		]);
		expect(Math.round(fraction! * 100)).toBe(99);
	});

	test('only a run whose phases have all ended reads 1', () => {
		const ended = [phase(DATA, 'succeeded', 11, 11), phase(INDICATORS, 'succeeded', 117, 117)];
		expect(runProgress(ended).fraction).toBe(1);
	});

	test('a phase that reused its output has no steps and is done', () => {
		const { segments } = runProgress([phase(DATA, 'skipped')]);
		expect(segments[0]).toEqual({ key: DATA, fill: 1, state: 'done' });
	});

	test('a phase whose steps are not listed yet reads zero, not a guess', () => {
		const { segments, fraction } = runProgress([phase(DATA, 'running')]);
		expect(segments[0]).toEqual({ key: DATA, fill: 0, state: 'running' });
		expect(fraction).toBe(0);
	});

	test('a phase shown from an earlier run is not part of this run', () => {
		// An indicators-only rerun: data preparation is history beside it.
		const progress = runProgress([
			{ ...phase(DATA, 'succeeded', 11, 11), inRun: false },
			phase(INDICATORS, 'running', 29, 58),
			phase(REPORT, 'blocked', 0, 1)
		]);
		expect(progress.segments.map((s) => s.key)).toEqual([INDICATORS, REPORT]);
		expect(progress.fraction).toBeCloseTo(0.25, 10);
	});

	test('a phase the server calls running is running, start instant or not', () => {
		const { segments } = runProgress([{ ...phase(DATA, 'running'), startedAt: null }]);
		expect(segments[0].state).toBe('running');
	});

	test('a stopped phase keeps the share it reached', () => {
		const { segments } = runProgress([phase(DATA, 'failed', 4, 11)]);
		expect(segments[0]).toEqual({ key: DATA, fill: 4 / 11, state: 'stopped' });
	});

	test('a run with no phases of its own has nothing to count', () => {
		expect(
			runProgress([{ ...phase(DATA, 'succeeded', 11, 11), inRun: false }]).fraction
		).toBeNull();
		expect(runProgress([]).fraction).toBeNull();
	});
});
