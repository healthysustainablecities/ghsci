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
	expect(runProgressCount({ kind: 'indicator_computation', items })).toEqual({
		count: 2,
		total: 3
	});
});

test('indicator run: live succeeded overlays the (stale) persisted flag', () => {
	const items = [item('a', false), item('b', false)];
	const live = liveFromSteps([
		{ key: 'a', status: 'succeeded' },
		{ key: 'b', status: 'running' }
	]);
	// 'a' succeeded live → computed; 'b' running → not computed.
	expect(runProgressCount({ kind: 'indicator_computation', items, live })).toEqual({
		count: 1,
		total: 2
	});
});

test('starting window: running compute with no live yet → 0 (not the stale catalog)', () => {
	// Recompute just clicked: the catalog still shows the PREVIOUS run's computed
	// flags. Without `running`, that would flash e.g. 3/3 then drop to 0/3.
	const items = [item('a', true), item('b', true), item('c', true)];
	expect(
		runProgressCount({ kind: 'indicator_computation', items, live: null, running: true })
	).toEqual({
		count: 0,
		total: 3
	});
	// Idle (not running) still shows the persisted computed count.
	expect(runProgressCount({ kind: 'indicator_computation', items, live: null })).toEqual({
		count: 3,
		total: 3
	});
});

test('apply run: count = terminal task steps, total = task total (items ignored)', () => {
	expect(runProgressCount({ kind: 'data_preparation', taskCounts: counts(3, 1, 7) })).toEqual({
		count: 4,
		total: 7
	});
});

test('no run / no data: zeroes', () => {
	expect(runProgressCount({ kind: null })).toEqual({ count: 0, total: 0 });
	expect(liveFromSteps(undefined)).toBeNull();
	expect(liveFromSteps([])).toBeNull();
});
