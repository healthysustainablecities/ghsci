import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Controllable GET (upload profiles, so the dropzone configures itself) + POST
// (the upload, returning a server path).
const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: post, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import GtfsSourceEditor from './GtfsSourceEditor.svelte';
import { projectStore, type GtfsSource } from '#lib/stores/project.svelte.js';

const gtfs = () => projectStore.config.sources.gtfs;

function todayYyyymmdd(): string {
	const d = new Date();
	const y = d.getFullYear();
	const m = String(d.getMonth() + 1).padStart(2, '0');
	const day = String(d.getDate()).padStart(2, '0');
	return `${y}${m}${day}`;
}

function seededFeed(over: Partial<GtfsSource> = {}): GtfsSource {
	return {
		loader: 'gtfs_loader',
		preset: null,
		params: { source_path: '/uploads/a.zip' },
		metadata: {
			title: 'TfL',
			attribution: '© TfL',
			license: 'Unknown',
			citations: ['a.zip'],
			short_name: 'a.zip'
		},
		...over
	};
}

function preflightSummary(overrides = {}) {
	return {
		feed_title: 'TfL',
		agency_names: ['TfL'],
		service_start_date: '20240101',
		service_end_date: '20241231',
		active_service_count: 1,
		active_trip_count: 12,
		in_window_trip_count: 12,
		stop_count: 3,
		usable_stop_count: 3,
		usable_stop_count_in_aoi: 3,
		served_stop_count: 3,
		served_stop_count_in_aoi: 3,
		in_window_trip_count_in_aoi: 12,
		route_types: [3],
		agencies: ['TfL'],
		direction_split_usable: true,
		...overrides
	};
}

function verifiedDiscoveryResponse(overrides = {}) {
	return {
		provider: 'mobilitydatabase',
		feeds: [
			{
				id: 'tfl',
				provider: 'mobilitydatabase',
				name: 'TfL',
				operator: 'Transport for London',
				location: 'London · GB',
				license: 'CC-BY-4.0',
				download_url: 'https://x/tfl/latest.zip',
				match_quality: 'verified',
				preflight: {
					status: 'ok',
					errors: [],
					warnings: [],
					suggested_dates: [],
					summary: preflightSummary()
				}
			}
		],
		rejected_count: 2,
		rejection_reasons: { 'provider bbox appears malformed': 2 },
		rejected: [],
		...overrides
	};
}

beforeEach(() => {
	localStorage.clear();
	get.mockReset();
	post.mockReset();
	get.mockImplementation((path: string) => {
		if (path.endsWith('/uploads/profiles'))
			return Promise.resolve({
				data: { gtfs_zip: { accept: '.zip', max_size_bytes: 1073741824 } },
				error: undefined
			});
		if (path.endsWith('/region'))
			return Promise.resolve({ data: { bbox: [-0.5, 51.4, 0.1, 51.6] }, error: undefined });
		return Promise.resolve({ data: undefined, error: undefined });
	});
	post.mockImplementation((path: string) => {
		if (path.endsWith('/uploads'))
			return Promise.resolve({
				data: { path: '/uploads/x.zip', filename: 'tfl-gtfs.zip', size_bytes: 4 },
				error: undefined
			});
		if (path.endsWith('/gtfs/preflight'))
			return Promise.resolve({
				data: {
					status: 'ok',
					errors: [],
					warnings: [],
					suggested_dates: [],
					summary: preflightSummary()
				},
				error: undefined
			});
		if (path.endsWith('/gtfs/discover-verified'))
			return Promise.resolve({ data: verifiedDiscoveryResponse(), error: undefined });
		return Promise.resolve({ data: undefined, error: undefined });
	});
	projectStore.id = 'p-test';
	// A configured (draft) region so fetch mode can derive a bbox without an apply.
	projectStore.config.region = { kind: 'bounds', bbox: [-0.5, 51.4, 0.1, 51.6] };
	// GTFS is optional — a project starts with no feeds (and must stay valid).
	projectStore.config.sources.gtfs = [];
	projectStore.config.methodology = 'legacy_v4_16';
});

async function mount() {
	return await render(Harness, { editor: GtfsSourceEditor, client: new QueryClient() });
}

test('routes region recovery to the current project instead of the retired flat settings URL', async () => {
	projectStore.config.region = { kind: 'place', query: '' };
	const screen = await mount();
	await expect
		.element(screen.getByRole('link', { name: 'Region' }))
		.toHaveAttribute('href', '/projects/p-test/settings/region');
});

test('settings order is what-is-measured (date, window) before where-it-comes-from (source)', async () => {
	// Deliberately the reverse of the original order. The mode select used to
	// come first and the analysis window last — and hidden until a feed existed —
	// which split one question across the panel and left `Source` (the mode) far
	// from the controls it belongs beside.
	await mount();
	const ids = ['#gtfs-date', '#gtfs-window', '#gtfs-mode'].map((sel) => {
		const el = document.querySelector(sel);
		expect(el).toBeTruthy();
		return el!;
	});
	for (let i = 0; i < ids.length - 1; i++) {
		const position = ids[i].compareDocumentPosition(ids[i + 1]);
		expect(position & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
	}
});

test('the analysis window is settable before any feed exists, and reaches discovery', async () => {
	// It used to be hidden until `feeds.length > 0` — so the one search where the
	// window could not be seen was the search it silently decided, because
	// discovery verifies every candidate against it.
	const screen = await mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await screen.getByLabelText(/analysis window/i).selectOptions('saturday_daytime');
	await screen.getByRole('button', { name: /find verified feeds/i }).click();
	const [, request] = post.mock.calls.find(([path]) =>
		String(path).endsWith('/gtfs/discover-verified')
	)!;
	expect(request.body).toMatchObject({ time_window: 'saturday_daytime' });
});

test('GTFS starts empty and valid (no feeds, no blank entry)', async () => {
	await mount();
	expect(gtfs()).toEqual([]);
});

test('configured feeds preflight on page load with date and bbox', async () => {
	projectStore.config.sources.gtfs = [
		seededFeed({ params: { source_path: '/uploads/a.zip', representative_date: '20240515' } })
	];

	await mount();

	await expect
		.poll(() => post.mock.calls.filter(([path]) => String(path).endsWith('/gtfs/preflight')).length)
		.toBe(1);
	const [, request] = post.mock.calls.find(([path]) => String(path).endsWith('/gtfs/preflight'))!;
	expect(request.body).toMatchObject({
		source_path: '/uploads/a.zip',
		representative_date: '20240515',
		bbox: [-0.5, 51.4, 0.1, 51.6]
	});
});

test('uploading a feed appends a COMPLETE entry — non-empty provenance, so the draft validates', async () => {
	const screen = await mount();
	expect(gtfs()).toEqual([]);
	await screen.getByLabelText('Source', { exact: true }).selectOptions('upload');
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	// Drive the dropzone's hidden file input (the upload network call is mocked).
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const file = new File([new Uint8Array([80, 75, 3, 4])], 'tfl-gtfs.zip', {
		type: 'application/zip'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.poll(() => gtfs()?.length).toBe(1);
	const f = gtfs()![0];
	expect(f.params.source_path).toBe('/uploads/x.zip');
	expect(f.params.representative_date).toBe('20240515');
	// The bug fix: every required metadata field is non-empty so SourceSelection
	// validates.
	expect(f.metadata.title).toBeTruthy();
	expect(f.metadata.attribution).toBeTruthy();
	expect(f.metadata.license).toBeTruthy();
	expect(f.metadata.citations.length).toBeGreaterThan(0);
});

test('uploading a feed without editing the date uses today as the default', async () => {
	const screen = await mount();
	await screen.getByLabelText('Source', { exact: true }).selectOptions('upload');
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const file = new File([new Uint8Array([80, 75, 3, 4])], 'tfl-gtfs.zip', {
		type: 'application/zip'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.poll(() => gtfs()?.length).toBe(1);
	expect(gtfs()![0].params.representative_date).toBe(todayYyyymmdd());
});

test('editing provenance updates the feed metadata', async () => {
	projectStore.config.sources.gtfs = [seededFeed()];
	const screen = await mount();
	await screen.getByText('Edit metadata').click();
	await screen.getByLabelText('Feed name').fill('London');
	await expect.poll(() => gtfs()?.[0]?.metadata.title).toBe('London');
});

test('the shared service date writes YYYYMMDD into every feed', async () => {
	projectStore.config.sources.gtfs = [
		seededFeed({ metadata: { ...seededFeed().metadata, short_name: 'a.zip' } }),
		seededFeed({ params: { source_path: '/uploads/b.zip' } })
	];
	const screen = await mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await expect.poll(() => gtfs()?.[0]?.params.representative_date).toBe('20240515');
	expect(gtfs()![1].params.representative_date).toBe('20240515');
});

test('date change rechecks feeds and stale preflight response does not overwrite current status', async () => {
	projectStore.config.sources.gtfs = [
		seededFeed({ params: { source_path: '/uploads/a.zip', representative_date: '20240515' } })
	];
	let resolveFirst: (value: unknown) => void = () => {};
	post.mockImplementation(
		(path: string, opts: { body?: { representative_date?: string } } = {}) => {
			if (path.endsWith('/gtfs/preflight') && opts.body?.representative_date === '20240515') {
				return new Promise((resolve) => {
					resolveFirst = resolve;
				});
			}
			if (path.endsWith('/gtfs/preflight'))
				return Promise.resolve({
					data: {
						status: 'ok',
						errors: [],
						warnings: [],
						suggested_dates: [],
						summary: preflightSummary({ served_stop_count_in_aoi: 7 })
					},
					error: undefined
				});
			return Promise.resolve({ data: undefined, error: undefined });
		}
	);

	const screen = await mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-16');
	resolveFirst({
		data: {
			status: 'error',
			errors: ['Old date failed.'],
			warnings: [],
			suggested_dates: [],
			summary: preflightSummary({ served_stop_count_in_aoi: 0 })
		},
		error: undefined
	});

	await expect.element(screen.getByText(/Ready/i)).toBeInTheDocument();
	expect(document.body.textContent).not.toContain('Old date failed.');
});

test('Remove deletes the feed', async () => {
	projectStore.config.sources.gtfs = [seededFeed()];
	const screen = await mount();
	await screen.getByRole('button', { name: /remove feed/i }).click();
	await expect.poll(() => gtfs()?.length).toBe(0);
});

test('Fetch mode lists region feeds; Add writes a complete fetch entry', async () => {
	const screen = await mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await screen.getByLabelText('Source', { exact: true }).selectOptions('fetch');
	await screen.getByRole('button', { name: /find verified feeds/i }).click();
	await expect.element(screen.getByText('TfL')).toBeInTheDocument();
	const [, request] = post.mock.calls.find(([path]) =>
		String(path).endsWith('/gtfs/discover-verified')
	)!;
	expect(request.body).toMatchObject({
		representative_date: '20240515',
		bbox: [-0.5, 51.4, 0.1, 51.6]
	});
	// One catalogue: the request names no provider.
	expect(request.body).not.toHaveProperty('provider');
	await expect.element(screen.getByText(/rejected candidates/i)).toBeInTheDocument();
	await screen.getByRole('button', { name: /^add$/i }).click();
	await expect.poll(() => gtfs()?.length).toBe(1);
	const f = gtfs()![0];
	// Identity only: a URL in the project would be one more thing to trust.
	expect(f.params.fetch).toEqual({ provider: 'mobilitydatabase', feed_id: 'tfl' });
	expect(f.params.representative_date).toBe('20240515');
	// Complete provenance from the candidate → the draft validates.
	expect(f.metadata.title).toBe('TfL');
	expect(f.metadata.attribution).toBeTruthy();
	expect(f.metadata.license).toBeTruthy();
	expect(f.metadata.citations.length).toBeGreaterThan(0);
});

test('configured feed metadata is readable and collapsed by default', async () => {
	projectStore.config.sources.gtfs = [
		seededFeed({
			metadata: {
				title: 'Gruppo Torinese Trasporti',
				attribution: 'Gruppo Torinese Trasporti',
				license: 'https://www.gtt.to.it/gtt_gtfs_license_with_a_long_url',
				citations: ['Agliè · Piemont · IT']
			}
		})
	];
	const screen = await mount();

	await expect
		.poll(() => document.body.textContent?.includes('Gruppo Torinese Trasporti'))
		.toBe(true);
	await expect
		.element(screen.getByText('https://www.gtt.to.it/gtt_gtfs_license_with_a_long_url'))
		.toBeInTheDocument();
	await expect.element(screen.getByText('Edit metadata')).toBeInTheDocument();
	expect((document.querySelector('details') as HTMLDetailsElement | null)?.open).toBe(false);
});

test('candidate row shows pending state and prevents duplicate add', async () => {
	let resolveDiscovery: (value: unknown) => void = () => {};
	post.mockImplementation((path: string) => {
		if (path.endsWith('/gtfs/discover-verified')) {
			return new Promise((resolve) => {
				resolveDiscovery = resolve;
			});
		}
		return Promise.resolve({ data: undefined, error: undefined });
	});
	const screen = await mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await screen.getByLabelText('Source', { exact: true }).selectOptions('fetch');
	await screen.getByRole('button', { name: /find verified feeds/i }).click();
	await expect.element(screen.getByRole('button', { name: /verifying feeds/i })).toBeDisabled();
	resolveDiscovery({ data: verifiedDiscoveryResponse(), error: undefined });
	await expect.element(screen.getByText('TfL')).toBeInTheDocument();
	const add = screen.getByRole('button', { name: /^add$/i });
	await add.click();
	await expect.poll(() => gtfs()?.length).toBe(1);
	await screen.getByRole('button', { name: /added/i }).click({ force: true });
	await expect.poll(() => gtfs()?.length).toBe(1);
});

test('hard-error preflight blocks uploaded feed', async () => {
	post.mockImplementation((path: string) => {
		if (path.endsWith('/uploads'))
			return Promise.resolve({
				data: { path: '/uploads/x.zip', filename: 'bad.zip', size_bytes: 4 },
				error: undefined
			});
		if (path.endsWith('/gtfs/preflight'))
			return Promise.resolve({
				data: {
					status: 'error',
					errors: ['No GTFS services are active on 20240515.'],
					warnings: [],
					suggested_dates: ['20240516'],
					summary: preflightSummary({
						agency_names: [],
						active_service_count: 0,
						active_trip_count: 0,
						in_window_trip_count: 0,
						stop_count: 0,
						usable_stop_count: 0,
						usable_stop_count_in_aoi: 0,
						served_stop_count: 0,
						served_stop_count_in_aoi: 0,
						in_window_trip_count_in_aoi: 0,
						route_types: [],
						agencies: [],
						direction_split_usable: false
					})
				},
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});
	const screen = await mount();
	await screen.getByLabelText('Source', { exact: true }).selectOptions('upload');
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const file = new File([new Uint8Array([80, 75, 3, 4])], 'bad.zip', {
		type: 'application/zip'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.element(screen.getByText(/No GTFS services are active/i)).toBeInTheDocument();
	expect(gtfs()).toEqual([]);
});

test('warning preflight allows feed and displays warning state', async () => {
	post.mockImplementation((path: string) => {
		if (path.endsWith('/uploads'))
			return Promise.resolve({
				data: { path: '/uploads/x.zip', filename: 'warn.zip', size_bytes: 4 },
				error: undefined
			});
		if (path.endsWith('/gtfs/preflight'))
			return Promise.resolve({
				data: {
					status: 'warning',
					errors: [],
					// Verbatim from `_gtfs_preflight.py` — a mock that invents its own copy is a test
					// that passes while documenting a message the API cannot emit.
					warnings: [
						'Some active trips have no direction_id; direction splitting will be disabled and headways pooled across directions. (Splitting would make gtfs-kit discard those trips entirely, losing the stops they serve.)'
					],
					suggested_dates: [],
					summary: preflightSummary({
						feed_title: 'Warning Feed',
						agency_names: ['Agency'],
						active_service_count: 1,
						active_trip_count: 4,
						in_window_trip_count: 4,
						stop_count: 2,
						usable_stop_count: 2,
						usable_stop_count_in_aoi: 2,
						served_stop_count: 2,
						served_stop_count_in_aoi: 2,
						in_window_trip_count_in_aoi: 4,
						route_types: [3],
						agencies: ['Agency'],
						direction_split_usable: false
					})
				},
				error: undefined
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});
	const screen = await mount();
	await screen.getByLabelText('Source', { exact: true }).selectOptions('upload');
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const file = new File([new Uint8Array([80, 75, 3, 4])], 'warn.zip', {
		type: 'application/zip'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.poll(() => gtfs()?.length).toBe(1);
	await expect.poll(() => document.body.textContent?.includes('Warnings')).toBe(true);
	await expect
		.poll(() => document.body.textContent?.includes('Some active trips have no direction_id'))
		.toBe(true);
});

test('a feed added AFTER the window was set inherits it — else the project cannot apply', async () => {
	// Regression. `time_window` / `date_range` / `service_days` are per-entry in the
	// config but the resolver REQUIRES every feed to declare the same value
	// (`_GTFS_APPLY_WINDOW_KNOBS`) and raises UnresolvableConfigError otherwise. A feed
	// added after the window was chosen carried NO window, so the second feed made the
	// whole project unapplyable — silently, until apply.
	//
	// `date_range` is in here on purpose: the editor does not surface it, but the
	// bundled example and any YAML-authored project carry one, so it must be inherited
	// from the existing feeds rather than from this editor's controls.
	projectStore.config.sources.gtfs = [
		seededFeed({
			params: {
				source_path: '/uploads/a.zip',
				representative_date: '20240515',
				time_window: { start: '06:30:00', end: '20:00:00' },
				date_range: ['20240401', '20240601']
			}
		})
	];

	const screen = await mount();
	await screen.getByLabelText('Source', { exact: true }).selectOptions('upload');
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const file = new File([new Uint8Array([80, 75, 3, 4])], 'second.zip', {
		type: 'application/zip'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));

	await expect.poll(() => gtfs()?.length).toBe(2);
	const added = gtfs()![1];
	expect(added.params.time_window).toEqual({ start: '06:30:00', end: '20:00:00' });
	expect(added.params.date_range).toEqual(['20240401', '20240601']);
	expect(added.params.representative_date).toBe('20240515');
});

async function uploadFirstFeed() {
	const screen = await mount();
	expect(gtfs()).toEqual([]);
	await screen.getByLabelText('Source', { exact: true }).selectOptions('upload');
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const file = new File([new Uint8Array([80, 75, 3, 4])], 'tfl-gtfs.zip', {
		type: 'application/zip'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));
	await expect.poll(() => gtfs()?.length).toBe(1);
	return screen;
}

test('a freshly uploaded FIRST feed carries the window the control is displaying', async () => {
	// Regression (F3). Omitting `time_window` is a valid config — the backend defaults it
	// — but `readiness.ts` then reports "Some GTFS feeds need attention" for a feed whose
	// window the control is showing right next to the warning, and it never clears unless
	// the user actively touches the select. Persist what we display. Under the default
	// methodology that is legacy GHSCI's 07:00–19:00, the window the backend measures a
	// project with none in.
	await uploadFirstFeed();
	expect(gtfs()![0].params.time_window).toEqual({ start: '07:00:00', end: '19:00:00' });
});

test('the window opens on the AM peak under a methodology that is not legacy GHSCI', async () => {
	projectStore.config.methodology = 'legacy_v0';
	await uploadFirstFeed();
	expect(gtfs()![0].params.time_window).toBe('weekday_am_peak');
});

test('a window the user picked before any feed exists is kept over the methodology default', async () => {
	const screen = await mount();
	await screen.getByLabelText('Analysis window').selectOptions('weekday_midday');
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await screen.getByLabelText('Source', { exact: true }).selectOptions('upload');
	const input = document.querySelector('input[type="file"]') as HTMLInputElement;
	const file = new File([new Uint8Array([80, 75, 3, 4])], 'tfl-gtfs.zip', {
		type: 'application/zip'
	});
	Object.defineProperty(input, 'files', { value: [file], configurable: true });
	input.dispatchEvent(new Event('change', { bubbles: true }));
	await expect.poll(() => gtfs()?.length).toBe(1);
	expect(gtfs()![0].params.time_window).toBe('weekday_midday');
});

test('a discovered feed is re-preflighted against the config it INHERITS, not the one it was found with', async () => {
	// Regression (round-5 D1). `onAddCandidate` used to cache the DISCOVERY preflight under
	// `feedKey(feed)`. But the added feed inherits the project-wide knobs (`date_range`,
	// `route_types`, ...) via `inheritedWindowParams()`, and `feedKey` INCLUDES them — so
	// the seeded key matched, the $effect skipped the feed as "already checked", and a GREEN
	// badge computed under different params was cached permanently. With the shipped example
	// (which carries a `date_range`), a discovered feed showed "Ready" for a config the
	// backend rejects with "No GTFS service runs on ANY date in [...]" — zero pt_stops.
	projectStore.config.sources.gtfs = [
		seededFeed({
			params: {
				source_path: '/uploads/a.zip',
				representative_date: '20240515',
				date_range: ['20240401', '20240601']
			}
		})
	];
	post.mockClear();

	await mount();
	await expect.poll(() => post.mock.calls.length).toBeGreaterThan(0);

	// Every preflight the editor issues must carry the feed's REAL date_range.
	const preflightCalls = post.mock.calls.filter((c) => String(c[0]).includes('/gtfs/preflight'));
	expect(preflightCalls.length).toBeGreaterThan(0);
	for (const call of preflightCalls) {
		expect((call[1] as { body: { date_range?: unknown } }).body.date_range).toEqual([
			'20240401',
			'20240601'
		]);
	}
});

test('a search superseded mid-flight does not paint its feeds under the new date', async () => {
	// The panel disables the search button while a search runs, but NOT the
	// date — so this is reachable with two clicks.
	let landFirst: (value: unknown) => void = () => {};
	post.mockImplementation(
		(path: string, opts: { body?: { representative_date?: string } } = {}) => {
			if (
				path.endsWith('/gtfs/discover-verified') &&
				opts.body?.representative_date === '20240515'
			) {
				return new Promise((resolve) => {
					landFirst = resolve;
				});
			}
			return Promise.resolve({ data: undefined, error: undefined });
		}
	);

	const screen = await mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await screen.getByLabelText('Source', { exact: true }).selectOptions('fetch');
	await screen.getByRole('button', { name: /find verified feeds/i }).click();
	// Change the date while the first search is still in flight.
	await screen.getByLabelText(/representative service date/i).fill('2024-05-22');
	landFirst({ data: verifiedDiscoveryResponse(), error: undefined });

	// The button has to come back, or the panel is stuck on "Verifying feeds...".
	await expect.element(screen.getByRole('button', { name: /find verified feeds/i })).toBeEnabled();
	expect(document.body.textContent).not.toContain('Transport for London');
});

test('a search superseded mid-flight does not report its error under the new date', async () => {
	let failFirst: (value: unknown) => void = () => {};
	post.mockImplementation(
		(path: string, opts: { body?: { representative_date?: string } } = {}) => {
			if (
				path.endsWith('/gtfs/discover-verified') &&
				opts.body?.representative_date === '20240515'
			) {
				return new Promise((_resolve, reject) => {
					failFirst = reject;
				});
			}
			return Promise.resolve({ data: undefined, error: undefined });
		}
	);

	const screen = await mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await screen.getByLabelText('Source', { exact: true }).selectOptions('fetch');
	await screen.getByRole('button', { name: /find verified feeds/i }).click();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-22');
	failFirst(new Error('Mobility Database is unreachable.'));

	await expect.element(screen.getByRole('button', { name: /find verified feeds/i })).toBeEnabled();
	// Asserted on the alert, NOT on the thrown message: the panel renders
	// `verifyError` through `problemMessage`, which ignores plain strings and
	// always prints "Feed discovery failed." — so looking for the original text
	// would pass whether or not the guard is there.
	expect(document.querySelector('[role="alert"]')).toBeNull();
});

test('changing the analysis window drops feeds verified against the old one', async () => {
	// The window is part of the discovery REQUEST — candidates are verified
	// against it — so it has to be part of what a displayed result set answers.
	projectStore.config.sources.gtfs = [
		seededFeed({
			params: {
				source_path: '/uploads/a.zip',
				representative_date: '20240515',
				time_window: 'weekday_am_peak'
			}
		})
	];
	const screen = await mount();
	await screen.getByLabelText('Source', { exact: true }).selectOptions('fetch');
	await screen.getByRole('button', { name: /find verified feeds/i }).click();
	await expect.element(screen.getByText('Transport for London')).toBeInTheDocument();

	await screen.getByLabelText(/analysis window/i).selectOptions('saturday_daytime');

	await expect.poll(() => document.body.textContent).not.toContain('Transport for London');
});

test('Cancel abandons an in-flight search without reporting it as a failure', async () => {
	let seen: AbortSignal | undefined;
	post.mockImplementation((path: string, opts: { signal?: AbortSignal } = {}) => {
		if (path.endsWith('/gtfs/discover-verified')) {
			seen = opts.signal;
			return new Promise((_resolve, reject) => {
				opts.signal?.addEventListener('abort', () => reject(new Error('aborted')));
			});
		}
		return Promise.resolve({ data: undefined, error: undefined });
	});

	const screen = await mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await screen.getByRole('button', { name: /find verified feeds/i }).click();
	// While pending the button carries an elapsed count, so a long wait reads as
	// working rather than hung.
	await expect
		.element(screen.getByRole('button', { name: /verifying feeds/i }))
		.toBeInTheDocument();

	await screen.getByRole('button', { name: /^cancel$/i }).click();

	await expect.element(screen.getByRole('button', { name: /find verified feeds/i })).toBeEnabled();
	expect(seen?.aborted).toBe(true);
	// A cancel is the user's own action; reporting it back as an error is noise.
	expect(document.querySelector('[role="alert"]')).toBeNull();
});

test('a discovery failure shows the reason the server gave, not a generic fallback', async () => {
	// `discoverVerifiedGtfs` already turns the problem document into a message.
	// The panel used to run that message through `problemMessage` a SECOND time,
	// which only reads `.detail`/`.title` off objects — so every failure, the 422
	// for a missing Transitland key included, printed "Feed discovery failed."
	post.mockImplementation((path: string) => {
		if (path.endsWith('/gtfs/discover-verified'))
			return Promise.resolve({
				data: undefined,
				error: {
					title: 'Provider needs a key',
					detail:
						'Transitland feed discovery requires an API key — set GHSCI_GTFS__TRANSITLAND_API_KEY.'
				}
			});
		return Promise.resolve({ data: undefined, error: undefined });
	});

	const screen = await mount();
	await screen.getByLabelText(/representative service date/i).fill('2024-05-15');
	await screen.getByRole('button', { name: /find verified feeds/i }).click();

	await expect
		.element(screen.getByRole('alert'))
		.toMatchTextContent(/GHSCI_GTFS__TRANSITLAND_API_KEY/);
});
