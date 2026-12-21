import { beforeEach, expect, it, vi } from 'vitest';
import type { AccessView, AccessViewQuery } from '#lib/api/access.js';

const { fetchAccessView } = vi.hoisted(() => ({ fetchAccessView: vi.fn() }));
vi.mock('#lib/api/access.js', () => ({ fetchAccessView }));

import { accessThreshold } from './accessThreshold.svelte';

const view = (threshold: number, unit = 'region'): AccessView => ({
	key: 'bar',
	destination: 'bar',
	destination_indefinite: 'a bar',
	unit,
	published: { threshold_m: 500, scoring: 'binary', statistic: 'share_within' },
	exploratory: threshold !== 500,
	horizon_m: 2000,
	area_files: [
		{ source_id: 'f1', name: 'one.gpkg' },
		{ source_id: 'f2', name: 'two.gpkg' }
	],
	groups:
		unit === 'region'
			? [{ feature_id: 'r', name: null, value: threshold / 100 }]
			: [{ feature_id: unit, name: unit, value: threshold / 10 }],
	raster_key: unit === 'region' ? `view-${threshold}` : null,
	distance_raster_key: null,
	no_result_raster_key: null
});

/** Answers at once with the view of the asked threshold (the published one without). */
const answer = (_p: string, _k: string, query: AccessViewQuery) =>
	Promise.resolve(view(query.threshold_m ?? 500, query.unit));

const rasterOf = (store: ReturnType<typeof accessThreshold>) => store.answer?.view.raster_key;

beforeEach(() => {
	localStorage.clear();
	fetchAccessView.mockReset();
});

it('starts at the published threshold and remembers per project', async () => {
	fetchAccessView.mockImplementation(answer);
	const first = accessThreshold('p1', 'bar');
	await vi.waitFor(() => expect(rasterOf(first)).toBe('view-500'));
	expect(first.value).toBe(500);
	first.set(800);
	await vi.waitFor(() => expect(rasterOf(first)).toBe('view-800'));
	first.dispose();

	const again = accessThreshold('p1', 'bar');
	await vi.waitFor(() => expect(rasterOf(again)).toBe('view-800'));
	expect(again.value).toBe(800);
	// Another project starts at its own published threshold.
	const other = accessThreshold('p2', 'bar');
	await vi.waitFor(() => expect(rasterOf(other)).toBe('view-500'));
});

it('starts at an off-grid published threshold exactly', async () => {
	fetchAccessView.mockImplementation((_p: string, _k: string, query: AccessViewQuery) => {
		const answered = view(query.threshold_m ?? 480, query.unit);
		return Promise.resolve({ ...answered, published: { ...answered.published, threshold_m: 480 } });
	});
	const store = accessThreshold('p1', 'bar');
	await vi.waitFor(() => expect(rasterOf(store)).toBe('view-480'));
	expect(store.value).toBe(480);
	expect(fetchAccessView).toHaveBeenCalledTimes(1);
});

it('clamps a stored threshold to the search limit', async () => {
	localStorage.setItem('ghsci:access-threshold:p1:bar', '2600');
	fetchAccessView.mockImplementation(answer);
	const store = accessThreshold('p1', 'bar');
	await vi.waitFor(() => expect(rasterOf(store)).toBe('view-2000'));
	expect(store.value).toBe(2000);
});

it('ignores a stale response, and has no current answer while reading', async () => {
	fetchAccessView.mockImplementation(answer);
	const store = accessThreshold('p1', 'bar');
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	const late: ((v: AccessView) => void)[] = [];
	fetchAccessView.mockImplementation(() => new Promise((resolve) => late.push(resolve)));
	store.set(800);
	await vi.waitFor(() => expect(late).toHaveLength(1));
	// The 500 m answer stays on screen, but it is not the 800 m one.
	expect(store.answer?.threshold).toBe(500);
	expect(store.current).toBeNull();
	store.set(1200);
	await vi.waitFor(() => expect(late).toHaveLength(2));
	late[1](view(1200));
	await vi.waitFor(() => expect(rasterOf(store)).toBe('view-1200'));
	late[0](view(800));
	await new Promise((resolve) => setTimeout(resolve, 10));
	expect(rasterOf(store)).toBe('view-1200');
	expect(store.current?.threshold).toBe(1200);
});

it('goes back to the answered threshold when a read fails', async () => {
	fetchAccessView.mockImplementation(answer);
	const store = accessThreshold('p1', 'bar');
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	fetchAccessView.mockRejectedValue(new Error('boom'));
	store.set(900);
	await vi.waitFor(() => expect(store.failed).toBe(true));
	expect(store.value).toBe(500);
	expect(store.current?.threshold).toBe(500);
	expect(localStorage.getItem('ghsci:access-threshold:p1:bar')).toBe('500');
});

it('reads every area file at the same threshold', async () => {
	fetchAccessView.mockImplementation(answer);
	const store = accessThreshold('p1', 'bar', true);
	store.set(800);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(800));
	expect(store.current?.areaGroups?.map((group) => group.feature_id)).toEqual([
		'area:f1',
		'area:f2'
	]);
	expect(fetchAccessView).toHaveBeenCalledWith(
		'p1',
		'bar',
		{ threshold_m: 800, unit: 'area:f2' },
		expect.any(AbortSignal)
	);
});
