import { describe, expect, test } from 'vitest';
import { PARK, runProgress, type TimedPhase } from './progress';

// The London run of 16 Oct 2026, phase by phase, in seconds from its start
// (control DB phase_runs). Its previous run is the estimate: 420 / 400 / 370 s,
// each within 10 % of what this run then took.
const T0 = Date.parse('2026-10-16T22:05:51Z');
const at = (seconds: number) => new Date(T0 + seconds * 1000).toISOString();
const LONDON = [
	{ key: 'data_preparation', start: 1, end: 444.3, expected: 420 },
	{ key: 'indicator_computation', start: 447.1, end: 830.8, expected: 400 },
	{ key: 'report_generation', start: 830.9, end: 1222, expected: 370 }
];

function londonAt(t: number, expected = true): TimedPhase[] {
	return LONDON.map((phase) => ({
		key: phase.key,
		status: t >= phase.end ? 'succeeded' : t >= phase.start ? 'running' : 'blocked',
		startedAt: t >= phase.start ? at(phase.start) : null,
		completedAt: t >= phase.end ? at(phase.end) : null,
		expectedSeconds: expected ? phase.expected : null,
		inRun: true
	}));
}

describe('runProgress', () => {
	test('replayed over the London run it rises steadily and never claims the end early', () => {
		let previous = 0;
		for (let t = 0; t < 1222; t += 1) {
			const { fraction } = runProgress(londonAt(t), T0 + t * 1000);
			expect(fraction).not.toBeNull();
			expect(fraction!).toBeGreaterThanOrEqual(previous);
			expect(fraction!).toBeLessThan(1);
			// Within 3 points of the truth (elapsed ÷ total) the whole way.
			expect(Math.abs(fraction! - t / 1222)).toBeLessThan(0.03);
			previous = fraction!;
		}
		expect(runProgress(londonAt(1222), T0 + 1222 * 1000).fraction).toBe(1);
	});

	test('two minutes in: a tenth done and about eighteen minutes left', () => {
		const progress = runProgress(londonAt(120), T0 + 120 * 1000);
		expect(progress.fraction).toBeCloseTo(0.1, 2);
		expect(progress.secondsLeft).toBe(1071);
		expect(progress.segments.map((s) => s.state)).toEqual(['running', 'queued', 'queued']);
		expect(progress.segments.map((s) => s.weight)).toEqual([420, 400, 370]);
	});

	test('a phase past its estimate is held short of full until it ends', () => {
		const progress = runProgress(londonAt(440), T0 + 440 * 1000);
		expect(progress.segments[0]).toMatchObject({ state: 'running', fill: PARK, parked: true });
		// Later phases remain, so it still says how long they take.
		expect(progress.overEstimate).toBe(false);
		expect(progress.secondsLeft).toBe(20 + 400 + 370);
	});

	test('the last phase past its estimate says so instead of a time', () => {
		const progress = runProgress(londonAt(1210), T0 + 1210 * 1000);
		expect(progress.overEstimate).toBe(true);
		expect(progress.secondsLeft).toBeNull();
		expect(progress.fraction).toBeLessThan(1);
	});

	test('a first run has no estimate: equal widths, no fraction, no time', () => {
		const progress = runProgress(londonAt(120, false), T0 + 120 * 1000);
		expect(progress.fraction).toBeNull();
		expect(progress.secondsLeft).toBeNull();
		expect(progress.segments.map((s) => s.weight)).toEqual([1, 1, 1]);
		expect(progress.segments[0]).toMatchObject({ state: 'running', fill: 0 });
	});

	test('one phase without history is enough to withhold the estimate', () => {
		const phases = londonAt(120);
		phases[2].expectedSeconds = null;
		expect(runProgress(phases, T0 + 120 * 1000).fraction).toBeNull();
	});

	test('a phase shown from an earlier run is not part of this run', () => {
		// An indicators-only rerun: data preparation is history beside it.
		const phases = londonAt(600).map((phase, index) => ({ ...phase, inRun: index > 0 }));
		const progress = runProgress(phases, T0 + 600 * 1000);
		expect(progress.segments.map((s) => s.key)).toEqual([
			'indicator_computation',
			'report_generation'
		]);
		expect(progress.fraction).toBeCloseTo((152.9 / 400) * (400 / 770), 3);
	});

	test('a phase the server calls running is running, start instant or not', () => {
		const phases = londonAt(0);
		phases[0] = { ...phases[0], status: 'running' };
		expect(runProgress(phases, T0).segments[0]).toMatchObject({ state: 'running', fill: 0 });
	});

	test('a stopped phase keeps the share it reached', () => {
		const phases = londonAt(231);
		phases[0] = { ...phases[0], status: 'failed', completedAt: at(231) };
		const progress = runProgress(phases, T0 + 300 * 1000);
		expect(progress.segments[0]).toMatchObject({ state: 'stopped' });
		expect(progress.segments[0].fill).toBeCloseTo(230 / 420, 5);
	});
});
