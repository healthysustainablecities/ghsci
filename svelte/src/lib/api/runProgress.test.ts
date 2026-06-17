import { expect, test } from 'vitest';
import { runProgressCount, liveFromSteps } from './runProgress';
import type { IndicatorListItem } from './indicators';

const item = (slug: string, computed: boolean): IndicatorListItem =>
	({ slug, computed }) as unknown as IndicatorListItem;

const counts = (succeeded: number, failed: number, total: number) =>
	({
		total,
		pending: 0,
		ready: 0,
		running: 0,
		succeeded,
		failed,
		skipped: 0,
		cancelled: 0
	}) as never;

test('indicator run: count = computed indicators, total = catalog size', () => {
	const items = [item('a', true), item('b', false), item('c', true)];
	// No live overlay → persisted `computed` flags decide.
	expect(runProgressCount({ kind: 'indicator_only', items })).toEqual({ count: 2, total: 3 });
});

test('indicator run: live succeeded overlays the (stale) persisted flag', () => {
	const items = [item('a', false), item('b', false)];
	const live = liveFromSteps([
		{ key: 'a', status: 'succeeded' },
		{ key: 'b', status: 'running' }
	]);
	// 'a' succeeded live → computed; 'b' running → not computed.
	expect(runProgressCount({ kind: 'indicator_only', items, live })).toEqual({
		count: 1,
		total: 2
	});
});

test('apply run: count = terminal task steps, total = task total (items ignored)', () => {
	expect(runProgressCount({ kind: 'apply', taskCounts: counts(3, 1, 7) })).toEqual({
		count: 4,
		total: 7
	});
});

test('no run / no data: zeroes', () => {
	expect(runProgressCount({ kind: null })).toEqual({ count: 0, total: 0 });
	expect(liveFromSteps(undefined)).toBeNull();
	expect(liveFromSteps([])).toBeNull();
});
