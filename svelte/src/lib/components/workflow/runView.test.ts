import { expect, test } from 'vitest';
import { runProgress } from '#lib/workflow/progress.js';
import { runView } from './runView';

function viewOf(done: number, total: number) {
	const phases = [
		{
			key: 'indicator_computation',
			status: 'running',
			startedAt: '2026-11-03T10:00:00Z',
			tasksTotal: total,
			tasksSucceeded: done
		}
	];
	return runView(runProgress(phases), phases, Date.parse('2026-11-03T10:10:00Z'));
}

test('the words, the figure and the fill are one count', () => {
	const view = viewOf(58, 116);
	expect(view.stepShort).toBe('58 of 116 done');
	expect(view.percent).toBe(50);
	expect(view.segments[0].fill).toBe(0.5);
	expect(view.labels[0].meta).toBe('58/116');
});

test('the count says what is done, not which step runs: none done reads 0', () => {
	expect(viewOf(0, 11).stepShort).toBe('0 of 11 done');
	expect(viewOf(0, 11).percent).toBe(0);
});

test('after the last step the bar says what it waits for, short of 100 %', () => {
	const view = viewOf(117, 117);
	expect(view.step).toBe('Publishing results');
	expect(view.percent).toBe(99);
});

test('a phase keeps moving while a long step holds its count still', () => {
	expect(viewOf(0, 1).segments[0].motion).toBe('sweep');
	expect(viewOf(5, 11).segments[0].motion).toBe('live');
});
