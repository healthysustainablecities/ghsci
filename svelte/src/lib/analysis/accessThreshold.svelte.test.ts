import { beforeEach, expect, it, vi } from 'vitest';
import type { AccessView, AccessViewQuery } from '#lib/api/access.js';

const { fetchAccessView } = vi.hoisted(() => ({ fetchAccessView: vi.fn() }));
vi.mock('#lib/api/access.js', () => ({ fetchAccessView }));

import { accessThreshold } from './accessThreshold.svelte';

const view = (threshold: number, unit = 'region'): AccessView => ({
	key: 'bar',
	unit,
	published: { threshold_m: 500, scoring: 'binary', statistic: 'share_within' },
	exploratory: threshold !== 500,
	horizon_m: 2000,
	area_files: [{ source_id: 'f1', name: 'areas.gpkg' }],
	groups: [{ feature_id: 'r', name: null, value: threshold / 100 }],
	raster_key: unit === 'region' ? `view-${threshold}` : null
});

/** Answers at once with the view of the asked threshold (the published one without). */
const answer = (_p: string, _k: string, query: AccessViewQuery) =>
	Promise.resolve(view(query.threshold_m ?? 500, query.unit));

beforeEach(() => {
	localStorage.clear();
	fetchAccessView.mockReset();
});

it('starts at the published threshold and remembers per project', async () => {
	fetchAccessView.mockImplementation(answer);
	const first = accessThreshold('p1', 'bar');
	await vi.waitFor(() => expect(first.view?.raster_key).toBe('view-500'));
	expect(first.value).toBe(500);
	first.set(800);
	await vi.waitFor(() => expect(first.view?.raster_key).toBe('view-800'));
	first.dispose();

	const again = accessThreshold('p1', 'bar');
	await vi.waitFor(() => expect(again.view?.raster_key).toBe('view-800'));
	expect(again.value).toBe(800);
	// Another project starts at its own published threshold.
	const other = accessThreshold('p2', 'bar');
	await vi.waitFor(() => expect(other.view?.raster_key).toBe('view-500'));
});

it('clamps a stored threshold to the search limit', async () => {
	localStorage.setItem('ghsci:access-threshold:p1:bar', '2600');
	fetchAccessView.mockImplementation(answer);
	const store = accessThreshold('p1', 'bar');
	await vi.waitFor(() => expect(store.view?.raster_key).toBe('view-2000'));
	expect(store.value).toBe(2000);
});

it('ignores a stale response', async () => {
	fetchAccessView.mockImplementation(answer);
	const store = accessThreshold('p1', 'bar');
	await vi.waitFor(() => expect(store.view).not.toBeNull());
	const late: ((v: AccessView) => void)[] = [];
	fetchAccessView.mockImplementation(
		(_p: string, _k: string, query: AccessViewQuery) =>
			new Promise((resolve) => late.push(() => resolve(view(query.threshold_m!))))
	);
	store.set(800);
	await vi.waitFor(() => expect(late).toHaveLength(1));
	store.set(1200);
	await vi.waitFor(() => expect(late).toHaveLength(2));
	late[1](view(1200));
	await vi.waitFor(() => expect(store.view?.raster_key).toBe('view-1200'));
	late[0](view(800));
	await new Promise((resolve) => setTimeout(resolve, 10));
	expect(store.view?.raster_key).toBe('view-1200');
});

it('reads the areas at the same threshold', async () => {
	fetchAccessView.mockImplementation(answer);
	const store = accessThreshold('p1', 'bar', true);
	store.set(800);
	await vi.waitFor(() => expect(store.areaView?.unit).toBe('area:f1'));
	expect(fetchAccessView).toHaveBeenLastCalledWith(
		'p1',
		'bar',
		{ threshold_m: 800, unit: 'area:f1' },
		expect.any(AbortSignal)
	);
});
