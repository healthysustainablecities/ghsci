import { render } from 'vitest-browser-svelte';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get, post, put } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { GET: get, POST: post, PUT: put } }));
const { toast } = vi.hoisted(() => ({ toast: { success: vi.fn(), dismiss: vi.fn() } }));
vi.mock('svelte-sonner', () => ({ toast }));
const { uploadFile } = vi.hoisted(() => ({ uploadFile: vi.fn() }));
vi.mock('#lib/api/uploads.js', () => ({ uploadFile }));
vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import TimetableSettings from './TimetableSettings.svelte';
import { projectStore, type GtfsSource } from '#lib/stores/project.svelte.js';

/** Press Undo in the last toast. */
const undo = () => toast.success.mock.lastCall![1].action.onClick();
const gtfs = () => projectStore.config.sources.gtfs ?? [];
type ProjectBody = { sources?: { gtfs?: GtfsSource[] } };

const candidate = (feed_id: string, operator: string, status = 'current') => ({
	provider: 'mobilitydatabase',
	feed_id,
	operator,
	name: null,
	place: 'Milan',
	official: true,
	status,
	score: 1,
	bbox: [9, 45, 9.3, 45.6],
	downloadable: true,
	license_url: 'https://dati.comune.milano.it/licence'
});

const CANDIDATES = {
	area_bbox: [9.03, 45.38, 9.29, 45.54],
	feeds: [
		candidate('mdb-2666', 'Azienda Trasporti Milanesi (ATM)'),
		candidate('mdb-855', 'Trenord'),
		candidate('tld-2236', 'STAV Vigevano', 'expired')
	],
	wide: [candidate('mdb-1077', 'NL national')]
};

const check = (over: Record<string, unknown> = {}) => ({
	version: '"v1"',
	dataset_id: null,
	size_bytes: 35 * 2 ** 20,
	modes: [0, 1, 3],
	service: { start: '20260914', end: '20261019' },
	stops_in_area: 3235,
	stops: { type: 'FeatureCollection', features: [] },
	stops_crc: 1,
	feed_info: null,
	...over
});

const DAYS = {
	hours: {
		start: '07:00:00',
		end: '19:00:00',
		days: ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'],
		is_default: true
	},
	default_hours: {
		start: '07:00:00',
		end: '19:00:00',
		days: ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'],
		is_default: true
	},
	pick: {
		kind: 'week',
		shared: { representative_date: '20260914', date_range: ['20260914', '20260921'] },
		per_feed: null
	}
};

const ready = (feed_id: string) => ({
	state: 'ready',
	done_bytes: 10,
	total_bytes: 10,
	problem: null,
	feed: {
		sha256: 'a'.repeat(64),
		dataset_id: `${feed_id}-202609140000`,
		size_bytes: 10,
		retrieved_at: '2026-10-13T08:00:00+00:00',
		modes: [0, 1, 3],
		service: { start: '20260914', end: '20261019' },
		stops_in_area: 3235,
		stops: null,
		stops_crc: 1,
		feed_info: null,
		representative_date: '20260914',
		date_range: ['20260914', '20260921'],
		served_stops_in_area: 3190
	}
});

// A distinct stops.txt per feed; Trenord runs to December, STAV ended in March 2025.
const DEFAULT_CHECKS: Record<string, unknown> = {
	'mdb-2666': check(),
	'mdb-855': check({
		modes: [2, 3],
		stops_in_area: 24,
		stops_crc: 7,
		service: { start: '20260726', end: '20261212' }
	}),
	'tld-2236': check({
		modes: [3],
		stops_in_area: 25,
		stops_crc: 9,
		service: { start: '20250307', end: '20250331' }
	}),
	'mdb-1077': check({ stops_crc: 11, stops_in_area: 2139 })
};

type Answer = { data?: unknown; error?: unknown; response?: { status: number } };
let checks: Record<string, () => Promise<Answer>>;
let download: () => Promise<Answer>;
let candidates: Record<string, unknown>;

beforeEach(() => {
	vi.useFakeTimers({ toFake: ['Date'] });
	vi.setSystemTime(new Date(2026, 9, 13, 12));
	get.mockReset();
	post.mockReset();
	put.mockReset();
	put.mockResolvedValue({ error: undefined });
	checks = {};
	download = async () => ({ data: ready('mdb-2666') });
	candidates = CANDIDATES;
	get.mockImplementation(
		async (path: string, options: { params: { path: Record<string, string> } }) => {
			if (path.endsWith('/uploads/profiles'))
				return { data: { gtfs_zip: { accept: '.zip', max_size_bytes: 2 ** 30 } } };
			if (path.endsWith('/gtfs/candidates')) return { data: candidates };
			if (path.endsWith('/gtfs/days')) return { data: DAYS };
			if (path.endsWith('/feeds/mobilitydatabase/{feed_id}')) {
				const id = options.params.path.feed_id;
				return (checks[id] ?? (async () => ({ data: DEFAULT_CHECKS[id] ?? check() })))();
			}
			if (path.endsWith('/gtfs/downloads/{download_id}')) return download();
			return { data: undefined };
		}
	);
	post.mockImplementation(async (path: string) => {
		if (path.endsWith('/gtfs/downloads')) return { data: { id: 'd'.repeat(32) } };
		if (path.endsWith('/regions/preview')) return { data: { bbox: [9, 45, 9.3, 45.6] } };
		return { data: undefined };
	});
	projectStore.id = 'p-test';
	projectStore.config.region = { kind: 'bounds', bbox: [9.04, 45.39, 9.28, 45.54] };
	projectStore.config.sources.gtfs = [];
	projectStore.config.methodology = 'legacy_v4_16';
	projectStore.config.target_year = 2026;
});

afterEach(() => vi.useRealTimers());

async function mount() {
	return await render(Harness, { editor: TimetableSettings, client: new QueryClient() });
}

function deferred(): { promise: Promise<Answer>; resolve: (a: Answer) => void } {
	let resolve!: (a: Answer) => void;
	const promise = new Promise<Answer>((r) => (resolve = r));
	return { promise, resolve };
}

test('a row is listed once its check finds stops in the area, in any order', async () => {
	const atm = deferred();
	const trenord = deferred();
	checks['mdb-2666'] = () => atm.promise;
	checks['mdb-855'] = () => trenord.promise;
	const screen = await mount();

	// STAV's check answers at once: it is listed, the two still checking are not.
	await expect.element(screen.getByRole('button', { name: 'Add STAV Vigevano' })).toBeVisible();
	expect(screen.getByRole('button', { name: 'Add Trenord' }).elements()).toHaveLength(0);

	trenord.resolve({ data: DEFAULT_CHECKS['mdb-855'] });
	const list = screen.getByRole('list', { name: 'Timetables' });
	await expect.element(list.getByText(/Rail, bus · 24 stops in your area/)).toBeVisible();
	expect(
		screen.getByRole('button', { name: 'Add Azienda Trasporti Milanesi (ATM)' }).elements()
	).toHaveLength(0);
	atm.resolve({ data: check() });
	await expect.element(list.getByText(/Metro, tram, bus · 3,235 stops in your area/)).toBeVisible();
	// It ends on 19 Oct: six days from 13 Oct.
	await expect.element(list.getByText('Ends in 6 days')).toBeVisible();
});

test('a timetable with no stops in the area is not listed', async () => {
	checks['mdb-855'] = async () => ({ data: check({ stops_in_area: 0, stops_crc: 7 }) });
	const screen = await mount();
	await expect
		.element(screen.getByRole('button', { name: 'Add Azienda Trasporti Milanesi (ATM)' }))
		.toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Add STAV Vigevano' })).toBeVisible();
	await expect.element(screen.getByText('3 of 3 timetables checked')).toBeInTheDocument();
	expect(screen.getByText('Trenord').elements()).toHaveLength(0);
	expect(screen.getByText(/can't be checked until added/).elements()).toHaveLength(0);
});

test('a search lists every match with its check, stops in the area or not', async () => {
	checks['mdb-855'] = async () => ({ data: check({ stops_in_area: 0, stops_crc: 7 }) });
	const screen = await mount();
	await screen.getByLabelText('Search timetables').fill('trenord');
	const list = screen.getByRole('list', { name: 'Timetables' });
	await expect.element(list.getByText('No stops in your area')).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Add Trenord' })).toBeVisible();
});

test('a row that cannot be checked folds into a line, and the others are listed', async () => {
	checks['mdb-855'] = async () => ({
		error: { code: 'gtfs_feed_unreadable', status: 422 },
		response: { status: 422 }
	});
	const screen = await mount();
	const fold = screen.getByText(
		"1 more timetable crosses your area but can't be checked until added"
	);
	await expect.element(fold).toBeVisible();
	await expect
		.element(
			screen
				.getByRole('list', { name: 'Timetables' })
				.getByText(/3,235 stops in your area/)
				.first()
		)
		.toBeVisible();
	await fold.click();
	await expect
		.element(
			screen
				.getByRole('list', { name: 'Timetables checked when added' })
				.getByText("Couldn't check it.")
		)
		.toBeVisible();
});

test('expired feeds are grouped, and national ones wait folded until opened', async () => {
	const screen = await mount();
	await expect
		.element(screen.getByText('Expired. Useful for a study of an earlier year.'))
		.toBeVisible();
	const folded = screen.getByText('National and international timetables', { exact: true });
	await expect.element(folded).toBeVisible();
	await vi.waitFor(() =>
		expect(
			get.mock.calls.some(
				([p, o]) => p.endsWith('{feed_id}') && o.params.path.feed_id === 'mdb-2666'
			)
		).toBe(true)
	);
	const askedNl = () =>
		get.mock.calls.some(
			([p, o]) => p.endsWith('{feed_id}') && o.params.path.feed_id === 'mdb-1077'
		);
	expect(askedNl()).toBe(false);
	await folded.click();
	await vi.waitFor(() => expect(askedNl()).toBe(true));
	await expect
		.element(
			screen
				.getByRole('list', { name: 'National and international timetables' })
				.getByText(/2,139 stops in your area/)
		)
		.toBeVisible();
});

test('two copies of one network are said to be the same, never hidden', async () => {
	checks['mdb-855'] = async () => ({ data: check({ stops_crc: 1 }) });
	const screen = await mount();
	await expect
		.element(screen.getByText('Same network as Azienda Trasporti Milanesi (ATM)'))
		.toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Add Trenord' })).toBeEnabled();
});

test('Add downloads the latest copy and leaves which copy to the source pin', async () => {
	checks['mdb-2666'] = async () => ({ data: check({ dataset_id: 'mdb-2666-202609140000' }) });
	const progress = deferred();
	download = () => progress.promise;
	const screen = await mount();

	await screen.getByRole('button', { name: 'Add Azienda Trasporti Milanesi (ATM)' }).click();
	expect(gtfs()).toHaveLength(1);
	const added = { provider: 'mobilitydatabase', feed_id: 'mdb-2666' };
	expect(gtfs()[0].params.fetch).toEqual(added);
	expect(gtfs()[0].metadata.title).toBe('Azienda Trasporti Milanesi (ATM)');
	// Checked once the draft holding it is saved (the autosave's debounce).
	await vi.waitFor(
		() =>
			expect(post).toHaveBeenCalledWith(
				'/api/v1/projects/{project_id}/gtfs/downloads',
				expect.objectContaining({ body: { ...added, dataset_id: null } })
			),
		{ timeout: 3000 }
	);
	const card = screen.getByRole('article', { name: 'Azienda Trasporti Milanesi (ATM)' });
	await expect.element(card).toHaveFocus();

	progress.resolve({ data: ready('mdb-2666') });
	await expect.element(card.getByText('Ready')).toBeVisible();
	await expect.element(card.getByText(/3,190 stops in your area · runs/)).toBeVisible();
	expect(gtfs()[0].params.fetch).toEqual(added);
});

function timetable(feed_id: string, params: Partial<GtfsSource['params']> = {}): GtfsSource {
	return {
		loader: 'gtfs_loader',
		preset: null,
		params: { fetch: { provider: 'mobilitydatabase', feed_id }, ...params },
		metadata: { title: feed_id, attribution: feed_id, license: 'Unknown', citations: [feed_id] }
	};
}

test('the days are picked from the timetables, and can be set instead', async () => {
	projectStore.config.sources.gtfs = [timetable('mdb-2666'), timetable('mdb-855')];
	const screen = await mount();
	await expect.element(screen.getByText(/full week inside all of them/)).toBeVisible();

	await screen.getByRole('button', { name: 'Change' }).click();
	await screen.getByRole('textbox').fill('2026-09-23');
	await screen.getByRole('button', { name: 'Use these days' }).click();
	for (const feed of gtfs()) {
		expect(feed.params.representative_date).toBe('20260921');
		expect(feed.params.date_range).toEqual(['20260921', '20260928']);
	}
	await expect.element(screen.getByText('Set by you.')).toBeVisible();

	await screen.getByRole('button', { name: 'Pick from the timetables' }).click();
	for (const feed of gtfs()) expect(feed.params).not.toHaveProperty('representative_date');
});

test('the hours are the method’s by default; others are written to every timetable', async () => {
	projectStore.config.sources.gtfs = [timetable('mdb-2666'), timetable('mdb-855')];
	const screen = await mount();
	const hours = screen.getByRole('combobox', { name: 'Hours' });
	await expect.element(hours).toHaveDisplayValue('Weekdays 07:00–19:00 (default)');
	await hours.selectOptions('Saturday daytime (09:00–18:00)');
	await vi.waitFor(() => {
		for (const feed of gtfs()) expect(feed.params.time_window).toBe('saturday_daytime');
	});
	await hours.selectOptions('Weekdays 07:00–19:00 (default)');
	await vi.waitFor(() => {
		for (const feed of gtfs()) expect(feed.params).not.toHaveProperty('time_window');
	});
});

test('with no study area the list says to set one', async () => {
	get.mockImplementation(async (path: string) => {
		if (path.endsWith('/gtfs/candidates'))
			return {
				error: { code: 'gtfs_no_study_area', status: 409, title: 'No study area' },
				response: { status: 409 }
			};
		return { data: undefined };
	});
	const screen = await mount();
	await expect
		.element(screen.getByText('Set the study area first: timetables are found for it.'))
		.toBeVisible();
	await expect
		.element(screen.getByRole('link', { name: 'Open Study area' }))
		.toHaveAttribute('href', '/projects/p-test/settings/study-area#boundary');
});

test('a pasted link is added and downloaded like a catalogue feed', async () => {
	const screen = await mount();
	await screen
		.getByLabelText('Link to a GTFS .zip')
		.fill('https://opendata.example/parma/gtfs.zip');
	await screen.getByRole('button', { name: 'Check' }).click();

	expect(gtfs()).toHaveLength(1);
	const fetch = gtfs()[0].params.fetch;
	expect(fetch).toMatchObject({ provider: 'url', url: 'https://opendata.example/parma/gtfs.zip' });
	expect(fetch?.feed_id).toMatch(/^link-[0-9a-f]{8}$/);
	expect(gtfs()[0].metadata.title).toBe('gtfs');
	await vi.waitFor(
		() =>
			expect(post).toHaveBeenCalledWith(
				'/api/v1/projects/{project_id}/gtfs/downloads',
				expect.objectContaining({
					body: {
						provider: 'url',
						feed_id: fetch?.feed_id,
						url: 'https://opendata.example/parma/gtfs.zip'
					}
				})
			),
		{ timeout: 3000 }
	);
	await expect.element(screen.getByText(/from opendata\.example/)).toBeVisible();
});

test('a link with a name and password in it is refused before it is saved', async () => {
	const screen = await mount();
	const field = screen.getByLabelText('Link to a GTFS .zip');
	await field.fill('https://user:secret@opendata.example/gtfs.zip');
	await screen.getByRole('button', { name: 'Check' }).click();
	await expect
		.element(screen.getByText(/This link cannot be used: give an https link/))
		.toBeVisible();
	await expect.element(field).toHaveAttribute('aria-invalid', 'true');
	expect(gtfs()).toHaveLength(0);
});

test('a link the browser repairs is saved as it reads it, so the draft saves and it is checked', async () => {
	// The draft's rule for a link (GtfsFetchSpec, the cases in
	// tests/fixtures/gtfs_links.json): `https://`, then a host with no name in it.
	put.mockImplementation(async (_path: string, { body }: { body: ProjectBody }) => {
		const links = (body.sources?.gtfs ?? []).map((f) => f.params.fetch?.url ?? '');
		return links.every((url) => !url || /^https:\/\/[^/@\\]+\//.test(url))
			? { error: undefined }
			: { error: { status: 422 }, response: { status: 422 } };
	});
	const screen = await mount();
	await screen.getByLabelText('Link to a GTFS .zip').fill('https:/opendata.example/parma/gtfs.zip'); // one slash missing
	await screen.getByRole('button', { name: 'Check' }).click();

	expect(gtfs()[0].params.fetch?.url).toBe('https://opendata.example/parma/gtfs.zip');
	expect(gtfs()[0].metadata.citations).toEqual(['https://opendata.example/parma/gtfs.zip']);
	await expect.element(screen.getByText('Ready')).toBeVisible();
	await vi.waitFor(() => expect(projectStore.syncStatus).toBe('synced'), { timeout: 3000 });
});

test('a link the server would refuse once the browser has read it is never saved', async () => {
	const screen = await mount();
	const field = screen.getByLabelText('Link to a GTFS .zip');
	await field.fill(`https://opendata.example/${'a'.repeat(2048)}/gtfs.zip`);
	await screen.getByRole('button', { name: 'Check' }).click();
	await expect.element(field).toHaveAttribute('aria-invalid', 'true');
	expect(gtfs()).toHaveLength(0);
});

test("a link's query string stays out of its citation", async () => {
	const screen = await mount();
	await screen
		.getByLabelText('Link to a GTFS .zip')
		.fill('https://opendata.example/gtfs.zip?api_key=s3cret');
	await screen.getByRole('button', { name: 'Check' }).click();
	expect(gtfs()[0].params.fetch?.url).toBe('https://opendata.example/gtfs.zip?api_key=s3cret');
	expect(gtfs()[0].metadata.citations).toEqual(['https://opendata.example/gtfs.zip']);
});

test('a link with a key is refused up front when the server cannot keep it', async () => {
	candidates = { ...CANDIDATES, link_keys: false };
	const screen = await mount();
	const field = screen.getByLabelText('Link to a GTFS .zip');
	await field.fill('https://opendata.example/gtfs.zip?api_key=s3cret');
	await screen.getByRole('button', { name: 'Check' }).click();
	await expect
		.element(screen.getByText(/This link has a key in it .* this server cannot keep one safe/))
		.toBeVisible();
	await expect.element(field).toHaveAttribute('aria-invalid', 'true');
	expect(gtfs()).toHaveLength(0);
	// A link without one is added as before.
	await field.fill('https://opendata.example/gtfs.zip');
	await screen.getByRole('button', { name: 'Check' }).click();
	expect(gtfs()).toHaveLength(1);
});

test('a link with a key is added when the server keeps it apart', async () => {
	candidates = { ...CANDIDATES, link_keys: true };
	const screen = await mount();
	await screen
		.getByLabelText('Link to a GTFS .zip')
		.fill('https://opendata.example/gtfs.zip?api_key=s3cret');
	await screen.getByRole('button', { name: 'Check' }).click();
	expect(gtfs()).toHaveLength(1);
});

test('a link the server refuses says why on its card', async () => {
	post.mockImplementation(async (path: string) => {
		if (path.endsWith('/gtfs/downloads'))
			return {
				error: { code: 'gtfs_link_refused', status: 422, title: 'This link cannot be used' },
				response: { status: 422 }
			};
		return { data: undefined };
	});
	const screen = await mount();
	await screen.getByLabelText('Link to a GTFS .zip').fill('https://10.0.0.1/gtfs.zip');
	await screen.getByRole('button', { name: 'Check' }).click();
	await expect
		.element(screen.getByText(/This link cannot be used: give an https link/))
		.toBeVisible();
});

test('a feed whose server sends it whole says it is checked when added', async () => {
	checks['mdb-855'] = async () => ({
		error: { code: 'gtfs_checked_on_add', status: 422, title: 'Checked on add' },
		response: { status: 422 }
	});
	const screen = await mount();
	await screen.getByText(/can't be checked until added/).click();
	const fold = screen.getByRole('list', { name: 'Timetables checked when added' });
	await expect.element(fold.getByText('Checked when you add it.')).toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Add Trenord' })).toBeEnabled();
	expect(fold.getByText("Couldn't check it.").elements()).toHaveLength(0);
});

const listed = (title: string, fetch: GtfsSource['params']['fetch']): GtfsSource => ({
	loader: 'gtfs_loader',
	preset: null,
	params: { fetch },
	metadata: { title, attribution: title, license: 'Unknown', citations: [title] }
});

test('a removed timetable returns to its place with Undo', async () => {
	const feeds = ['ATM', 'Trenord', 'STAV'].map((title) =>
		listed(title, { provider: 'mobilitydatabase', feed_id: title })
	);
	projectStore.config.sources.gtfs = feeds;
	const screen = await mount();
	await screen.getByRole('button', { name: 'Remove Trenord' }).click();
	expect(gtfs().map((f) => f.metadata.title)).toEqual(['ATM', 'STAV']);

	undo();
	expect(gtfs()).toEqual(feeds);
	await expect.element(screen.getByRole('article', { name: 'Trenord' })).toBeVisible();
});

test('a removed link is not offered back: the server dropped its key with it', async () => {
	toast.success.mockClear();
	projectStore.config.sources.gtfs = [
		listed('Feed', { provider: 'url', feed_id: 'link-1', url: 'https://example.org/feed.zip' })
	];
	const screen = await mount();
	await screen.getByRole('button', { name: 'Remove Feed' }).click();
	expect(gtfs()).toEqual([]);
	expect(toast.success).not.toHaveBeenCalled();
});

test('adding a timetable does not stop another being sent', async () => {
	let stopped = false;
	let arrive: (value: unknown) => void = () => {};
	uploadFile.mockImplementation((_file, _kind, { signal }) => {
		signal.addEventListener('abort', () => (stopped = true));
		return new Promise((resolve) => (arrive = resolve));
	});
	const screen = await mount();
	const add = screen.getByRole('button', { name: 'Add Azienda Trasporti Milanesi (ATM)' });
	await expect.element(add).toBeVisible();
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const files = new DataTransfer();
	files.items.add(new File(['x'], 'mine.zip'));
	input.files = files.files;
	input.dispatchEvent(new Event('change', { bubbles: true }));
	await add.click();
	expect(gtfs()).toHaveLength(1);
	expect(stopped).toBe(false);
	arrive({ path: '/uploads/mine.zip', filename: 'mine.zip', size_bytes: 1 });
	await expect.poll(() => gtfs().length).toBe(2);
	await expect.element(screen.getByRole('button', { name: 'Add another' })).toBeVisible();
});
