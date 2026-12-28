import { QueryClient } from '@tanstack/svelte-query';
import { flushSync } from 'svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { render } from 'vitest-browser-svelte';
import type { AccessMode, AccessView } from '#lib/api/access.js';
import { createAppQueryClient } from '#lib/api/queryClient.js';
import { PERCENT_BREAKS, walkingBars, walkingScale } from '#lib/choropleth/index.js';

const { get, apiFetch } = vi.hoisted(() => ({ get: vi.fn(), apiFetch: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get }, apiFetch }));

import InClient from '#lib/test/InClient.svelte';
import { createAccessController, type AccessController } from './accessController.svelte.js';

type Query = { threshold_m?: number; unit?: string; statistic?: string; breaks?: number[] };
type Asked = { path: { project_id: string; key: string }; query: Query };

const view = (key: string, threshold: number, unit = 'region', published = 500): AccessView => ({
	key,
	destination: key,
	destination_indefinite: `a ${key}`,
	unit,
	published: { threshold_m: published, scoring: 'binary', statistic: 'share_within' },
	exploratory: threshold !== published,
	horizon_m: 2000,
	area_files: [
		{ source_id: 'f1', name: 'one.gpkg' },
		{ source_id: 'f2', name: 'two.gpkg' }
	],
	groups: [{ feature_id: unit, name: null, value: threshold / 100 }],
	raster_key: unit === 'region' ? `${key}-${threshold}` : null,
	distance_raster_key: null,
	no_result_raster_key: null,
	classes: null
});
/** The same read as a walking distance: its two rasters, and one square per bar. */
const walk = (key: string, breaks: number[] | undefined, unit = 'region', horizon = 2000) => ({
	...view(key, 500, unit),
	exploratory: true,
	horizon_m: horizon,
	groups: [{ feature_id: unit, name: null, value: 350 }],
	distance_raster_key: unit === 'region' ? `${key}-walk` : null,
	no_result_raster_key: unit === 'region' ? `${key}-none` : null,
	classes: breaks ? { breaks, cells: [...breaks, 0].map(() => 1), population: null } : null
});
const ok = (data: unknown) => ({ data, error: undefined, response: { status: 200 } });
const refused = (code: string, status = 409) => ({
	data: undefined,
	error: { code },
	response: { status }
});
/** Answers at once with the view of the asked threshold (the published one without). */
const answers = (_path: string, { params }: { params: Asked }) =>
	Promise.resolve(
		ok(
			params.query.statistic
				? walk(params.path.key, params.query.breaks, params.query.unit)
				: {
						...view(params.path.key, params.query.threshold_m ?? 500, params.query.unit),
						classes: params.query.breaks
							? {
									breaks: params.query.breaks,
									cells: [params.query.threshold_m ?? 500, 0, 0, 0, 0],
									population: null
								}
							: null
					}
		)
	);

const input = $state({
	projectId: 'p1',
	key: 'bar' as string | null,
	version: 'v1' as string | null,
	areas: false,
	mode: 'within' as AccessMode
});
/** A controller in a page of its own, as after a reload. */
async function open(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
	let store!: AccessController;
	const setup = () => (store = createAccessController(() => input));
	const { unmount } = await render(InClient, { client, setup });
	return { store, unmount };
}
const change = (next: Partial<typeof input>) => {
	Object.assign(input, next);
	flushSync();
};
const shown = (store: AccessController) => store.answer?.view.raster_key;
const reads = () => get.mock.calls.length;
const queries = () => get.mock.calls.map((call) => (call[1] as { params: Asked }).params.query);

beforeEach(() => {
	localStorage.clear();
	change({ projectId: 'p1', key: 'bar', version: 'v1', areas: false, mode: 'within' });
	get.mockReset();
	get.mockImplementation(answers);
	apiFetch.mockReset();
	apiFetch.mockImplementation(() => Promise.resolve(Response.json({ tiles: [] })));
});

test('starts at the published distance and remembers the chosen one per project', async () => {
	const first = await open();
	await vi.waitFor(() => expect(first.store.value).toBe(500));
	// One read, and one set of tiles: the published raster is this view's.
	expect(reads()).toBe(1);
	expect(first.store.paint).toBeNull();
	expect(first.store.legend).toMatchObject({
		title: 'Residents within 500 m (%)',
		fullName: 'Residents within 500 m of a bar',
		about: {
			summary:
				"A square's value is the share of its street points within 500 m of a bar. It is not a count of residents."
		},
		notes: ['Uncoloured squares have no street points to measure from.']
	});
	first.store.set(800);
	await vi.waitFor(() => expect(first.store.current?.threshold).toBe(800));
	expect(first.store.paint?.rasterUrl).toBe('/api/v1/projects/p1/rasters/bar-800.json');
	first.store.set(500);
	await vi.waitFor(() => expect(first.store.current?.threshold).toBe(500));
	expect(first.store.paint).toBeNull();
	first.store.set(800);
	await first.unmount();

	const again = await open();
	await vi.waitFor(() => expect(again.store.current?.threshold).toBe(800));
	change({ projectId: 'p2' });
	await vi.waitFor(() => expect(again.store.current?.threshold).toBe(500));
});

test('starts at an off-grid published distance exactly', async () => {
	get.mockImplementation((_path: string, { params }: { params: Asked }) =>
		Promise.resolve(ok(view('bar', params.query.threshold_m ?? 480, 'region', 480)))
	);
	const { store } = await open();
	await vi.waitFor(() => expect(store.current?.threshold).toBe(480));
	expect(store.value).toBe(480);
	expect(reads()).toBe(1);
});

test('a stored distance stops at the search limit', async () => {
	localStorage.setItem('ghsci:access-threshold:p1:bar', '2600');
	const { store } = await open();
	await vi.waitFor(() => expect(store.current?.threshold).toBe(2000));
	expect(store.value).toBe(2000);
});

test('an answer that comes late is not shown, and none is current while one is read', async () => {
	const { store } = await open();
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	const late: ((answer: unknown) => void)[] = [];
	get.mockImplementation(() => new Promise((resolve) => late.push(resolve)));
	store.set(800);
	await vi.waitFor(() => expect(late).toHaveLength(1));
	expect(store.answer?.threshold).toBe(500);
	expect(store.current).toBeNull();
	store.set(1200);
	await vi.waitFor(() => expect(late).toHaveLength(2));
	late[1](ok(view('bar', 1200)));
	await vi.waitFor(() => expect(store.current?.threshold).toBe(1200));
	late[0](ok(view('bar', 800)));
	await new Promise((resolve) => setTimeout(resolve, 10));
	expect(shown(store)).toBe('bar-1200');
});

test('a distance that cannot be read goes back to the answered one', async () => {
	const { store } = await open();
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	store.set(700);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(700));
	get.mockRejectedValue(new Error('down'));
	store.set(900);
	await vi.waitFor(() => expect(store.failed).toBe(true));
	await vi.waitFor(() => expect(store.current?.threshold).toBe(700));
	// What the reader chose is kept: the next visit asks for it again.
	expect(localStorage.getItem('ghsci:access-threshold:p1:bar')).toBe('900');
	get.mockImplementation(answers);
	store.set(1000);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(1000));
	expect(store.failed).toBe(false);
});

test('a distance that could not be read is read on Try again', async () => {
	const { store } = await open();
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	get.mockRejectedValue(new Error('down'));
	store.set(900);
	await vi.waitFor(() => expect(store.failed).toBe(true));
	expect(store.value).toBe(500);
	get.mockImplementation(answers);
	store.retry();
	await vi.waitFor(() => expect(store.current?.threshold).toBe(900));
	expect(store.failed).toBe(false);

	get.mockRejectedValue(new Error('down'));
	change({ mode: 'distance' });
	await vi.waitFor(() => expect(store.failed).toBe(true));
	get.mockImplementation(answers);
	store.retry();
	await vi.waitFor(() => expect(store.answer?.mode).toBe('distance'));
	expect(store.failed).toBe(false);
});

test('new results whose first read fails go to their published distance, and say so', async () => {
	const { store } = await open();
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	store.set(800);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(800));
	get.mockImplementation((path: string, init: { params: Asked }) =>
		init.params.query.threshold_m ? Promise.reject(new Error('down')) : answers(path, init)
	);
	change({ version: 'v2' });
	await vi.waitFor(() => expect(store.failed).toBe(true));
	await vi.waitFor(() => expect(store.current?.threshold).toBe(500));
	expect(store.value).toBe(500);
	// The failure was of those results, for that destination.
	get.mockImplementation(answers);
	change({ version: 'v3' });
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	expect(store.failed).toBe(false);
});

test('a distance that failed is asked for again on coming back to its destination', async () => {
	localStorage.setItem('ghsci:access-threshold:p1:bar', '900');
	get.mockImplementation((path: string, init: { params: Asked }) =>
		init.params.query.threshold_m ? Promise.reject(new Error('down')) : answers(path, init)
	);
	const { store } = await open();
	await vi.waitFor(() => expect(store.failed).toBe(true));
	expect(store.value).toBe(500);
	change({ key: 'cafe' });
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	expect(store.failed).toBe(false);
	get.mockImplementation(answers);
	store.set(600);
	change({ key: 'bar' });
	await vi.waitFor(() => expect(store.current?.threshold).toBe(900));
	expect(store.failed).toBe(false);
});

test('a distance a run holds back is waited for', async () => {
	const { store } = await open();
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	store.set(700);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(700));
	get.mockResolvedValue(refused('pipeline_running'));
	const before = reads();
	store.set(900);
	await vi.waitFor(() => expect(reads()).toBeGreaterThan(before));
	await new Promise((resolve) => setTimeout(resolve, 10));
	expect(store.failed).toBe(false);
	expect(store.value).toBe(900);
	expect(store.current).toBeNull();
	// The last answer stays on the map meanwhile, not the published one.
	expect(shown(store)).toBe('bar-700');
	expect(store.paint?.rasterUrl).toMatch(/bar-700/);
});

test('a failed first read is failed, with no answer; results without the view are not', async () => {
	get.mockRejectedValue(new Error('down'));
	const { store } = await open();
	await vi.waitFor(() => expect(store.failed).toBe(true));
	expect(store.answer).toBeNull();

	get.mockResolvedValue(refused('precondition_failed'));
	const before = reads();
	change({ key: 'cafe' });
	await vi.waitFor(() => expect(reads()).toBeGreaterThan(before));
	await new Promise((resolve) => setTimeout(resolve, 10));
	expect(store.failed).toBe(false);
	expect(store.answer).toBeNull();
});

test('new results are read again, and the old answer is not offered for them', async () => {
	const { store } = await open();
	await vi.waitFor(() => expect(store.value).toBe(500));
	store.set(800);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(800));
	const before = reads();
	change({ version: 'v2' });
	expect(store.answer).toBeNull();
	await vi.waitFor(() => expect(store.current?.threshold).toBe(800));
	expect(reads()).toBe(before + 2);
});

test('another destination never shows the last one’s answer', async () => {
	const { store } = await open();
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	store.set(800);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(800));
	change({ key: 'cafe' });
	expect(store.answer).toBeNull();
	await vi.waitFor(() => expect(store.answer?.view.key).toBe('cafe'));
	expect(store.value).toBe(500);
	change({ key: null });
	expect([store.value, store.answer, store.paint]).toEqual([null, null, null]);
});

test('reads every area file at the same distance, and leaves the squares alone', async () => {
	change({ areas: true });
	const { store } = await open();
	await vi.waitFor(() => expect(store.value).toBe(500));
	store.set(800);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(800));
	expect(store.current?.areaGroups?.map((group) => [group.feature_id, group.value])).toEqual([
		['area:f1', 8],
		['area:f2', 8]
	]);
	expect(store.paint).toBeNull();
});

test('a raster the server pruned is written again by reading its view, once', async () => {
	apiFetch.mockImplementation(() => Promise.resolve(new Response('', { status: 404 })));
	const { store } = await open();
	await vi.waitFor(() => expect(store.value).toBe(500));
	store.set(800);
	const at800 = () => queries().filter((query) => query.threshold_m === 800).length;
	// The view at 800 m, and that one again.
	await vi.waitFor(() => expect(at800()).toBe(2));
	await vi.waitFor(() => expect(apiFetch).toHaveBeenCalledTimes(2));
	// Gone again: the control goes back to the distance that can be drawn.
	await vi.waitFor(() => expect(store.failed).toBe(true));
	await vi.waitFor(() => expect(store.current?.threshold).toBe(500));
	expect([store.value, store.paint]).toEqual([500, null]);
	await new Promise((resolve) => setTimeout(resolve, 50));
	expect(at800()).toBe(2);
	expect(apiFetch).toHaveBeenCalledTimes(2);
});

test('the walking distance is read at the limits of its chart, and painted from both rasters', async () => {
	change({ mode: 'distance' });
	const { store } = await open();
	await vi.waitFor(() => expect(store.answer?.mode).toBe('distance'));
	// The published view first: it says how far the search went.
	expect(queries()).toEqual([
		{ breaks: [...PERCENT_BREAKS] },
		{ statistic: 'median_distance', breaks: walkingBars(2000) }
	]);
	expect(store.paint).toMatchObject({
		rasterUrl: '/api/v1/projects/p1/rasters/bar-walk.json',
		noneUrl: '/api/v1/projects/p1/rasters/bar-none.json',
		scale: walkingScale(2000)
	});
	expect([350, Infinity].map(store.paint!.format!)).toEqual(['350 m', 'More than 2 km']);
	expect(store.answer?.view.classes?.breaks).toEqual(walkingBars(2000));
	expect(store.legend).toMatchObject({
		title: 'Walking distance (km)',
		fullName: 'Walk to the nearest bar',
		about: {
			summary:
				"The middle walking distance of the square's street points. A point that reaches nothing within 2 km counts as the farthest."
		},
		notes: ['Uncoloured squares have no street points to measure from.']
	});
});

test('a short search is counted and coloured no further than it went', async () => {
	get.mockImplementation((_path: string, { params }: { params: Asked }) =>
		Promise.resolve(ok(walk('bar', params.query.breaks, 'region', 1000)))
	);
	change({ mode: 'distance' });
	const { store } = await open();
	await vi.waitFor(() => expect(store.answer?.mode).toBe('distance'));
	expect(queries()[1].breaks).toEqual(walkingBars(1000));
	expect(store.paint?.scale).toEqual(walkingScale(1000));
	expect(store.legend?.notes).toHaveLength(1);
});

test.each([
	[700, '>0.5 km includes squares farther than 700 m, the search limit.'],
	[3000, '>2 km includes squares farther than 3 km, the search limit.']
])(
	'a search of %i m, past the last limit, says what the last class holds',
	async (search, note) => {
		get.mockImplementation((_path: string, { params }: { params: Asked }) =>
			Promise.resolve(ok(walk('bar', params.query.breaks, 'region', search)))
		);
		change({ mode: 'distance' });
		const { store } = await open();
		await vi.waitFor(() => expect(store.answer?.mode).toBe('distance'));
		expect(store.legend?.notes?.[1]).toBe(note);
	}
);

test('the shares are counted at the percentages, whatever the slider holds', async () => {
	const { store } = await open();
	await vi.waitFor(() => expect(store.answer?.view.classes?.cells[0]).toBe(500));
	store.set(800);
	await vi.waitFor(() => expect(store.answer?.view.classes?.cells[0]).toBe(800));
	expect(store.answer?.view.classes?.breaks).toEqual([...PERCENT_BREAKS]);
	expect(store.paint?.scale.breaks).toEqual([...PERCENT_BREAKS]);
	expect(store.answer?.mode).toBe('within');
});

test('going back from the walking distance restores the distance held before', async () => {
	const { store } = await open();
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	store.set(800);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(800));
	change({ mode: 'distance' });
	await vi.waitFor(() => expect(store.answer?.mode).toBe('distance'));
	expect(store.value).toBe(800);
	change({ mode: 'within' });
	await vi.waitFor(() => expect(store.current?.threshold).toBe(800));
	expect([store.answer?.mode, store.current?.mode, shown(store)]).toEqual([
		'within',
		'within',
		'bar-800'
	]);
});

test('a walking distance a run holds back keeps the last answer until the run lets go', async () => {
	const { store } = await open(createAppQueryClient());
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	store.set(800);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(800));
	get.mockResolvedValue(refused('pipeline_running'));
	const before = reads();
	change({ mode: 'distance' });
	await vi.waitFor(() => expect(reads()).toBeGreaterThan(before));
	await new Promise((resolve) => setTimeout(resolve, 10));
	expect([store.answer?.mode, shown(store), store.failed]).toEqual(['within', 'bar-800', false]);
	expect(store.paint?.rasterUrl).toMatch(/bar-800/);
	expect(store.current).toBeNull();
	get.mockImplementation(answers);
	await vi.waitFor(() => expect(store.answer?.mode).toBe('distance'), { timeout: 5000 });
});

test('a walking distance that cannot be read is failed, and leaves the slider alone', async () => {
	const { store } = await open();
	await vi.waitFor(() => expect(store.current).not.toBeNull());
	store.set(800);
	await vi.waitFor(() => expect(store.current?.threshold).toBe(800));
	get.mockRejectedValue(new Error('down'));
	change({ mode: 'distance' });
	await vi.waitFor(() => expect(store.failed).toBe(true));
	expect([store.answer?.mode, store.value]).toEqual(['within', 800]);
	change({ mode: 'within' });
	expect([store.failed, store.current?.threshold]).toEqual([false, 800]);
});

test('the areas are asked for the walking distance without limits to count at', async () => {
	change({ areas: true, mode: 'distance' });
	const { store } = await open();
	await vi.waitFor(() => expect(store.answer?.mode).toBe('distance'));
	const ofAreas = queries().filter((query) => query.unit);
	expect(ofAreas).toContainEqual({ statistic: 'median_distance', unit: 'area:f1' });
	expect(ofAreas.filter((query) => query.breaks)).toEqual([]);
	expect(store.answer?.areaGroups?.map((group) => group.value)).toEqual([350, 350]);
	expect(store.paint).toBeNull();
});

test('a pruned raster of the squares past the search is written again too', async () => {
	apiFetch.mockImplementation((url: string) =>
		Promise.resolve(
			url.includes('none') ? new Response('', { status: 404 }) : Response.json({ tiles: [] })
		)
	);
	change({ mode: 'distance' });
	const { store } = await open();
	await vi.waitFor(() => expect(store.answer?.mode).toBe('distance'));
	await vi.waitFor(() => expect(reads()).toBe(3));
	expect(queries()[2]).toEqual(queries()[1]);
});

test('a view is on its way until it answers, fails, is held by a run, or does not exist', async () => {
	const late: ((answer: unknown) => void)[] = [];
	const wait = () => new Promise((resolve) => late.push(resolve));
	get.mockImplementation(wait);
	change({ mode: 'distance' });
	const { store } = await open();
	expect(store.reading).toBe(true);
	// The published view first, then the distance.
	await vi.waitFor(() => expect(late).toHaveLength(1));
	late[0](ok(view('bar', 500)));
	await vi.waitFor(() => expect(late).toHaveLength(2));
	expect([store.answer?.mode, store.reading]).toEqual(['within', true]);
	late[1](ok(walk('bar', walkingBars(2000))));
	await vi.waitFor(() => expect(store.reading).toBe(false));
	expect(store.answer?.mode).toBe('distance');

	for (const [key, refusal] of [
		['cafe', refused('boom', 400)],
		['shop', refused('pipeline_running')],
		['park', refused('precondition_failed')]
	] as const) {
		get.mockImplementation((path: string, init: { params: Asked }) =>
			init.params.query.statistic ? Promise.resolve(refusal) : answers(path, init)
		);
		change({ key });
		expect(store.reading).toBe(true);
		await vi.waitFor(() => expect(store.reading).toBe(false));
		expect(store.answer?.mode).toBe('within');
	}
	change({ key: null });
	expect(store.reading).toBe(false);
});
