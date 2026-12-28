import { QueryClient } from '@tanstack/svelte-query';
import { flushSync } from 'svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { render } from 'vitest-browser-svelte';
import type { AccessView } from '#lib/api/access.js';

const { get, apiFetch } = vi.hoisted(() => ({ get: vi.fn(), apiFetch: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get }, apiFetch }));

import InClient from '#lib/test/InClient.svelte';
import { createAccessController, type AccessController } from './accessController.svelte.js';

type Query = { threshold_m?: number; unit?: string };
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
const ok = (data: unknown) => ({ data, error: undefined, response: { status: 200 } });
const refused = (code: string, status = 409) => ({
	data: undefined,
	error: { code },
	response: { status }
});
/** Answers at once with the view of the asked threshold (the published one without). */
const answers = (_path: string, { params }: { params: Asked }) =>
	Promise.resolve(ok(view(params.path.key, params.query.threshold_m ?? 500, params.query.unit)));

const input = $state({
	projectId: 'p1',
	key: 'bar' as string | null,
	version: 'v1' as string | null,
	areas: false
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

beforeEach(() => {
	localStorage.clear();
	change({ projectId: 'p1', key: 'bar', version: 'v1', areas: false });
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
	expect(first.store.rasterUrl).toBeUndefined();
	expect(first.store.legendTitle).toMatch(/500 m of a bar/);
	first.store.set(800);
	await vi.waitFor(() => expect(first.store.current?.threshold).toBe(800));
	expect(first.store.rasterUrl).toBe('/api/v1/projects/p1/rasters/bar-800.json');
	first.store.set(500);
	await vi.waitFor(() => expect(first.store.current?.threshold).toBe(500));
	expect(first.store.rasterUrl).toBeUndefined();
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
	expect(store.rasterUrl).toMatch(/bar-700/);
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
	expect([store.value, store.answer, store.rasterUrl]).toEqual([null, null, undefined]);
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
	expect(store.rasterUrl).toBeUndefined();
});

test('a raster the server pruned is written again by reading its view, once', async () => {
	apiFetch.mockImplementation(() => Promise.resolve(new Response('', { status: 404 })));
	const { store } = await open();
	await vi.waitFor(() => expect(store.value).toBe(500));
	store.set(800);
	// The published view, the one at 800 m, and that one again.
	await vi.waitFor(() => expect(reads()).toBe(3));
	await vi.waitFor(() => expect(apiFetch).toHaveBeenCalledTimes(2));
	await new Promise((resolve) => setTimeout(resolve, 50));
	expect(reads()).toBe(3);
	expect(apiFetch).toHaveBeenCalledTimes(2);
});
