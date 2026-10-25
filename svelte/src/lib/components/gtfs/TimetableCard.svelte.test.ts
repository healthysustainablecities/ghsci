// The timetable card, mounted in the real editor: the review of 2026-10-15,
// items 12, 13, 14, o (polling) and 11 (a link listed twice), and the notes for
// untimed stops (5) and days outside a timetable's dates (6).
import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: post, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import TimetablesEditor from './TimetablesEditor.svelte';
import { projectStore, type GtfsSource } from '#lib/stores/project.svelte.js';

const gtfs = () => projectStore.config.sources.gtfs ?? [];
const DOWNLOADS = '/api/v1/projects/{project_id}/gtfs/downloads';

const HOURS = {
	start: '07:00:00',
	end: '19:00:00',
	days: ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'],
	is_default: true
};
const DAYS = {
	hours: HOURS,
	default_hours: HOURS,
	pick: {
		kind: 'week',
		shared: { representative_date: '20260914', date_range: ['20260914', '20260921'] },
		per_feed: null
	}
};

const facts = (over: Record<string, unknown> = {}) => ({
	sha256: 'a'.repeat(64),
	dataset_id: 'OLD',
	size_bytes: 10,
	retrieved_at: '2026-10-13T08:00:00+00:00',
	modes: [3],
	service: { start: '20260101', end: '20261231' },
	stops_in_area: 40,
	stops: null,
	stops_crc: 1,
	feed_info: null,
	representative_date: '20260914',
	date_range: ['20260914', '20260921'],
	served_stops_in_area: 30,
	untimed_stops_in_area: 0,
	...over
});
const ready = (feed: Record<string, unknown>) => ({
	data: { state: 'ready', done_bytes: 10, total_bytes: 10, problem: null, feed }
});

type Answer = { data?: unknown; error?: unknown; response?: { status: number } };
/** The download each id answers, by the id the POST gave. */
let downloads: Record<string, () => Promise<Answer>>;
let latest: Record<string, unknown> | undefined;

beforeEach(() => {
	vi.useFakeTimers({ toFake: ['Date'] });
	vi.setSystemTime(new Date(2026, 9, 13, 12));
	get.mockReset();
	post.mockReset();
	downloads = {};
	latest = undefined;
	get.mockImplementation(
		async (path: string, options: { params: { path: Record<string, string> } }) => {
			if (path.endsWith('/uploads/profiles'))
				return { data: { gtfs_zip: { accept: '.zip', max_size_bytes: 2 ** 30 } } };
			if (path.endsWith('/gtfs/candidates'))
				return { data: { area_bbox: null, feeds: [], wide: [] } };
			if (path.endsWith('/gtfs/days')) return { data: DAYS };
			if (path.endsWith('/feeds/mobilitydatabase/{feed_id}')) return { data: latest };
			if (path.endsWith('/gtfs/downloads/{download_id}'))
				return (
					downloads[options.params.path.download_id] ??
					(async () => ({ error: { status: 404 }, response: { status: 404 } }))
				)();
			return { data: undefined };
		}
	);
	// The server's id names the copy asked for, as `start_gtfs_download` does.
	post.mockImplementation(async (path: string, options: { body: Record<string, unknown> }) => {
		if (path.endsWith('/gtfs/downloads'))
			return { data: { id: String(options.body.dataset_id ?? 'x').padEnd(32, '0') } };
		return { data: undefined };
	});
	projectStore.id = 'p-test';
	projectStore.config.region = { kind: 'bounds', bbox: [9.04, 45.39, 9.28, 45.54] };
	projectStore.config.methodology = 'legacy_v4_16';
	projectStore.config.target_year = 2026;
	projectStore.config.sources.gtfs = [];
});

afterEach(() => vi.useRealTimers());

const id = (dataset: string) => dataset.padEnd(32, '0');

function timetable(fetch: NonNullable<GtfsSource['params']['fetch']>): GtfsSource {
	return {
		loader: 'gtfs_loader',
		preset: null,
		params: { fetch },
		metadata: { title: 'ATM', attribution: 'ATM', license: 'Unknown', citations: ['ATM'] }
	};
}

async function mount() {
	return await render(Harness, { editor: TimetablesEditor, client: new QueryClient() });
}

const posted = () =>
	post.mock.calls.filter(([path]) => path === DOWNLOADS).map(([, options]) => options.body);

test('the newer copy is downloaded and pinned with its own hash', async () => {
	projectStore.config.sources.gtfs = [
		timetable({
			provider: 'mobilitydatabase',
			feed_id: 'mdb-2666',
			dataset_id: 'OLD',
			sha256: 'a'.repeat(64)
		})
	];
	latest = { dataset_id: 'NEW', service: null, stops_in_area: 40, modes: [3] };
	downloads[id('OLD')] = async () => ready(facts());
	downloads[id('NEW')] = async () => ready(facts({ dataset_id: 'NEW', sha256: 'b'.repeat(64) }));
	const screen = await mount();
	await expect.element(screen.getByText('Ready')).toBeVisible();

	await screen.getByRole('button', { name: 'Use the newer copy' }).click();
	await vi.waitFor(() =>
		expect(gtfs()[0].params.fetch).toEqual({
			provider: 'mobilitydatabase',
			feed_id: 'mdb-2666',
			dataset_id: 'NEW',
			sha256: 'b'.repeat(64)
		})
	);
	expect(posted().map((body) => body.dataset_id)).toEqual(['OLD', 'NEW']);
});

test('the facts of another copy are never pinned', async () => {
	projectStore.config.sources.gtfs = [
		timetable({ provider: 'mobilitydatabase', feed_id: 'mdb-2666', dataset_id: 'NEW' })
	];
	// The download answers with the facts of the copy pinned before.
	downloads[id('NEW')] = async () => ready(facts({ dataset_id: 'OLD' }));
	const screen = await mount();
	await expect.element(screen.getByText('Ready')).toBeVisible();
	await new Promise((r) => setTimeout(r, 300));
	expect(gtfs()[0].params.fetch?.sha256).toBeUndefined();
});

test('Try again reads the download anew, so the card moves on', async () => {
	projectStore.config.sources.gtfs = [
		timetable({ provider: 'mobilitydatabase', feed_id: 'mdb-2666', dataset_id: 'OLD' })
	];
	let failed = true;
	downloads[id('OLD')] = async () =>
		failed
			? {
					data: {
						state: 'failed',
						done_bytes: 0,
						total_bytes: null,
						feed: null,
						problem: 'gtfs_feed_unreadable'
					}
				}
			: ready(facts());
	const screen = await mount();
	await expect.element(screen.getByText("Couldn't download it.")).toBeVisible();

	failed = false;
	await screen.getByRole('button', { name: 'Try again' }).click();
	await expect.element(screen.getByText('Ready')).toBeVisible();
});

test('a change of the hours checks the timetable again', async () => {
	projectStore.config.sources.gtfs = [
		timetable({ provider: 'mobilitydatabase', feed_id: 'mdb-2666', dataset_id: 'OLD' })
	];
	downloads[id('OLD')] = async () => ready(facts());
	const screen = await mount();
	await expect.element(screen.getByText('Ready')).toBeVisible();
	await vi.waitFor(() => expect(posted()).toHaveLength(1));

	projectStore.config.sources.gtfs = gtfs().map((f) => ({
		...f,
		params: { ...f.params, time_window: { start: '06:00:00', end: '09:00:00' } }
	}));
	await vi.waitFor(() => expect(posted()).toHaveLength(2), { timeout: 5000 });
});

test('a download the server forgot twice is a failure, and polling stops', async () => {
	projectStore.config.sources.gtfs = [
		timetable({ provider: 'mobilitydatabase', feed_id: 'mdb-2666', dataset_id: 'OLD' })
	];
	const screen = await mount();
	await expect.element(screen.getByText("Couldn't download it.")).toBeVisible();
	expect(posted()).toHaveLength(2); // the first ask, and the one restart
	const polls = () => get.mock.calls.filter(([path]) => path.endsWith('{download_id}')).length;
	const before = polls();
	await new Promise((r) => setTimeout(r, 2000));
	expect(polls()).toBe(before);
});

test('stops without times and days past the timetable are said on the card', async () => {
	projectStore.config.sources.gtfs = [
		timetable({ provider: 'mobilitydatabase', feed_id: 'mdb-2666', dataset_id: 'OLD' })
	];
	downloads[id('OLD')] = async () =>
		ready(facts({ untimed_stops_in_area: 2, service: { start: '20260101', end: '20260916' } }));
	const screen = await mount();
	await expect
		.element(
			screen.getByText('2 stops in your area have no times in this timetable and are left out.')
		)
		.toBeVisible();
	await expect
		.element(screen.getByText(/the days measured outside that are left out/))
		.toBeVisible();
});

// Plan GTFS-3: b (two copies of one feed), c (a study year's copy), f (checks
// answered out of order), g (a link whose file changed).

function named(title: string, fetch: NonNullable<GtfsSource['params']['fetch']>): GtfsSource {
	return { ...timetable(fetch), metadata: { ...timetable(fetch).metadata, title } };
}

test('two copies of one feed are two cards; removing one leaves the other its check', async () => {
	projectStore.config.sources.gtfs = [
		named('ATM 2023', {
			provider: 'mobilitydatabase',
			feed_id: 'mdb-2666',
			dataset_id: 'Y2023',
			sha256: 'a'.repeat(64)
		}),
		named('ATM 2026', {
			provider: 'mobilitydatabase',
			feed_id: 'mdb-2666',
			dataset_id: 'Y2026',
			sha256: 'b'.repeat(64)
		})
	];
	downloads[id('Y2023')] = async () =>
		ready(facts({ dataset_id: 'Y2023', served_stops_in_area: 111 }));
	downloads[id('Y2026')] = async () =>
		ready(facts({ dataset_id: 'Y2026', sha256: 'b'.repeat(64), served_stops_in_area: 222 }));
	const screen = await mount();
	const kept = screen.getByRole('article', { name: 'ATM 2026' });
	await expect.element(screen.getByRole('article', { name: 'ATM 2023' })).toBeVisible();
	await expect.element(kept.getByText(/222 stops in your area/)).toBeVisible();

	await screen.getByRole('button', { name: 'Remove ATM 2023' }).click();
	expect(gtfs().map((f) => f.params.fetch?.dataset_id)).toEqual(['Y2026']);
	// The same card, still showing its own check: it is not handed the removed one's.
	expect(kept.getByText(/222 stops in your area/).elements()).toHaveLength(1);
	expect(screen.getByText(/111 stops in your area/).elements()).toHaveLength(0);
	await new Promise((r) => setTimeout(r, 300));
	expect(kept.getByText(/222 stops in your area/).elements()).toHaveLength(1);
});

test('a copy pinned for the study year is never offered the newer copy', async () => {
	projectStore.config.target_year = 2023;
	projectStore.config.sources.gtfs = [
		named('ATM', {
			provider: 'mobilitydatabase',
			feed_id: 'mdb-2666',
			dataset_id: 'OLD',
			sha256: 'a'.repeat(64)
		}),
		// Added with "Use the 2023 copy".
		named('Trenord', {
			provider: 'mobilitydatabase',
			feed_id: 'mdb-855',
			dataset_id: 'Y2023',
			sha256: 'b'.repeat(64),
			pinned_for: 'study_year'
		})
	];
	latest = { dataset_id: 'NEW', service: null, stops_in_area: 40, modes: [3] };
	downloads[id('OLD')] = async () => ready(facts());
	downloads[id('Y2023')] = async () =>
		ready(facts({ dataset_id: 'Y2023', sha256: 'b'.repeat(64) }));
	const screen = await mount();
	const atm = screen.getByRole('article', { name: 'ATM' });
	const year = screen.getByRole('article', { name: 'Trenord' });
	// The latest copy was read: the copy pinned as the latest is offered it.
	await expect.element(atm.getByRole('button', { name: 'Use the newer copy' })).toBeVisible();
	await expect.element(year.getByText('Ready')).toBeVisible();
	expect(year.getByText('A newer copy is available.').elements()).toHaveLength(0);
	expect(year.getByRole('button', { name: 'Use the newer copy' }).elements()).toHaveLength(0);
});

test('a slow check never replaces the check of newer inputs', async () => {
	projectStore.config.sources.gtfs = [
		timetable({ provider: 'mobilitydatabase', feed_id: 'mdb-2666', dataset_id: 'OLD' })
	];
	let answer!: () => void;
	const slow = new Promise<void>((go) => (answer = go));
	let asked = 0;
	post.mockImplementation(async (path: string) => {
		if (!path.endsWith('/gtfs/downloads')) return { data: undefined };
		asked += 1;
		if (asked === 1) {
			await slow;
			return { data: { id: id('FIRST') } };
		}
		return { data: { id: id('SECOND') } };
	});
	downloads[id('FIRST')] = async () => ready(facts({ served_stops_in_area: 111 }));
	downloads[id('SECOND')] = async () => ready(facts({ served_stops_in_area: 222 }));
	const screen = await mount();
	await vi.waitFor(() => expect(posted()).toHaveLength(1), { timeout: 3000 });

	// New hours, saved: checked again while the first check is still being asked for.
	projectStore.config.sources.gtfs = gtfs().map((f) => ({
		...f,
		params: { ...f.params, time_window: { start: '06:00:00', end: '09:00:00' } }
	}));
	await vi.waitFor(
		() => expect(screen.getByText(/222 stops in your area/).elements()).toHaveLength(1),
		{ timeout: 5000 }
	);
	answer();
	await new Promise((r) => setTimeout(r, 500));
	expect(screen.getByText(/222 stops in your area/).elements()).toHaveLength(1);
	expect(screen.getByText(/111 stops in your area/).elements()).toHaveLength(0);
});

test('a link whose file changed can be pinned to the file as it is now', async () => {
	const url = 'https://opendata.example/parma/gtfs.zip';
	projectStore.config.sources.gtfs = [
		timetable({ provider: 'url', feed_id: 'link-1', url, sha256: 'a'.repeat(64) })
	];
	post.mockImplementation(async (path: string, options: { body: Record<string, unknown> }) =>
		path.endsWith('/gtfs/downloads')
			? { data: { id: id(options.body.sha256 ? 'PINNED' : 'AFRESH') } }
			: { data: undefined }
	);
	downloads[id('PINNED')] = async () => ({
		data: {
			state: 'failed',
			done_bytes: 0,
			total_bytes: null,
			feed: null,
			problem: 'gtfs_feed_changed'
		}
	});
	downloads[id('AFRESH')] = async () => ready(facts({ dataset_id: null, sha256: 'b'.repeat(64) }));
	const screen = await mount();
	await expect
		.element(screen.getByText('This timetable changed since it was added.'))
		.toBeVisible();

	await screen.getByRole('button', { name: 'Use the newer copy' }).click();
	await expect.element(screen.getByText('Ready')).toBeVisible();
	await vi.waitFor(() =>
		expect(gtfs()[0].params.fetch).toEqual({
			provider: 'url',
			feed_id: 'link-1',
			url,
			sha256: 'b'.repeat(64)
		})
	);
	expect(posted().at(-1)).toEqual({ provider: 'url', feed_id: 'link-1', url, sha256: null });
});

test('a link already listed is not added twice', async () => {
	const url = 'https://opendata.example/parma/gtfs.zip';
	projectStore.config.sources.gtfs = [
		timetable({ provider: 'url', feed_id: 'link-1', url, sha256: 'a'.repeat(64) })
	];
	downloads[id('x')] = async () => ready(facts());
	const screen = await mount();
	await screen.getByRole('button', { name: 'Add another timetable' }).click();
	await screen.getByLabelText('Link to a GTFS .zip').fill(url);
	await screen.getByRole('button', { name: 'Check' }).click();
	expect(gtfs()).toHaveLength(1);
	await expect.element(screen.getByRole('article', { name: 'ATM' })).toHaveFocus();
});
