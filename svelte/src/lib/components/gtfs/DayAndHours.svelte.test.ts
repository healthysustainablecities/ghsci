// The days and hours a project's timetables are measured in: the review of
// 2026-10-15, item 15. Hours the backend cannot measure are said and never
// saved; days the new hours do not measure go back to being picked; the days
// route's refusal is shown, and so is a check refused for its days.
import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: post, PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import TimetableSettings from './TimetableSettings.svelte';
import { projectStore, type GtfsSource } from '#lib/stores/project.svelte.js';

const gtfs = () => projectStore.config.sources.gtfs ?? [];
const WEEKDAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'];
const HOURS = { start: '07:00:00', end: '19:00:00', days: WEEKDAYS, is_default: true };

type Answer = { data?: unknown; error?: unknown; response?: { status: number } };
let days: () => Promise<Answer>;
let download: () => Promise<Answer>;

beforeEach(() => {
	get.mockReset();
	post.mockReset();
	days = async () => ({
		data: {
			hours: HOURS,
			default_hours: HOURS,
			pick: { kind: 'week', shared: null, per_feed: null }
		}
	});
	download = async () => ({
		data: { state: 'queued', done_bytes: 0, total_bytes: null, problem: null, feed: null }
	});
	get.mockImplementation(async (path: string) => {
		if (path.endsWith('/gtfs/days')) return days();
		if (path.endsWith('/gtfs/downloads/{download_id}')) return download();
		return { data: undefined };
	});
	post.mockImplementation(async (path: string) =>
		path.endsWith('/gtfs/downloads') ? { data: { id: 'd'.repeat(32) } } : { data: undefined }
	);
	projectStore.id = 'p-test';
	projectStore.config.region = { kind: 'bounds', bbox: [9.04, 45.39, 9.28, 45.54] };
	projectStore.config.methodology = 'legacy_v4_16';
	projectStore.config.target_year = 2026;
	projectStore.config.sources.gtfs = [];
});

function timetable(params: Partial<GtfsSource['params']> = {}): GtfsSource {
	return {
		loader: 'gtfs_loader',
		preset: null,
		params: { fetch: { provider: 'mobilitydatabase', feed_id: 'mdb-2666' }, ...params },
		metadata: { title: 'ATM', attribution: 'ATM', license: 'Unknown', citations: ['ATM'] }
	};
}

async function mount() {
	return await render(Harness, { editor: TimetableSettings, client: new QueryClient() });
}

test('a band time that cannot be read is said and not saved', async () => {
	projectStore.config.sources.gtfs = [
		timetable({ time_window: { start: '07:00:00', end: '10:00:00' } })
	];
	const screen = await mount();
	await screen.getByLabelText('Window start').fill('7h');
	await screen.getByLabelText('Window end').click(); // leave the field: it commits
	await expect.element(screen.getByText('Write each time as HH:MM, such as 07:30.')).toBeVisible();
	expect(gtfs()[0].params.time_window).toEqual({ start: '07:00:00', end: '10:00:00' });
});

test('a band that ends before it starts is said and not saved', async () => {
	projectStore.config.sources.gtfs = [
		timetable({ time_window: { start: '07:00:00', end: '10:00:00' } })
	];
	const screen = await mount();
	await screen.getByLabelText('Window end').fill('06:00:00');
	await screen.getByLabelText('Window start').click();
	await expect.element(screen.getByText(/The end must be after the start/)).toBeVisible();
	expect(gtfs()[0].params.time_window).toEqual({ start: '07:00:00', end: '10:00:00' });
});

test('a time with no seconds and a one-digit hour is saved as HH:MM:SS', async () => {
	projectStore.config.sources.gtfs = [
		timetable({ time_window: { start: '07:00:00', end: '10:00:00' } })
	];
	const screen = await mount();
	await screen.getByLabelText('Window start').fill('6:30');
	await screen.getByLabelText('Window end').click();
	await vi.waitFor(() =>
		expect(gtfs()[0].params.time_window).toEqual({ start: '06:30:00', end: '10:00:00' })
	);
	await expect.element(screen.getByLabelText('Window start')).toHaveValue('06:30');
});

test('days set that the new hours do not measure are picked again', async () => {
	// Monday 14 September, under weekday hours.
	projectStore.config.sources.gtfs = [
		timetable({ representative_date: '20260914', date_range: ['20260914', '20260921'] })
	];
	const screen = await mount();
	const hours = screen.getByRole('combobox', { name: 'Hours' });
	await hours.selectOptions('Saturday daytime (09:00–18:00)');
	await vi.waitFor(() => {
		expect(gtfs()[0].params.time_window).toBe('saturday_daytime');
		expect(gtfs()[0].params).not.toHaveProperty('representative_date');
		expect(gtfs()[0].params).not.toHaveProperty('date_range');
	});
});

// Plan GTFS-3 d: every timetable's own days, not only days all of them share.
test("a timetable's own days the new hours do not measure are picked again", async () => {
	const own = (feed_id: string, days: Partial<GtfsSource['params']>) =>
		timetable({ fetch: { provider: 'mobilitydatabase', feed_id }, ...days });
	projectStore.config.sources.gtfs = [
		// A weekday week of its own ("Use its own days"); a Saturday of its own,
		// which the new hours measure; and no days of its own.
		own('mdb-2666', { representative_date: '20260914', date_range: ['20260914', '20260921'] }),
		own('mdb-855', { representative_date: '20260919' }),
		own('mdb-1077', {})
	];
	const screen = await mount();
	await screen
		.getByRole('combobox', { name: 'Hours' })
		.selectOptions('Saturday daytime (09:00–18:00)');
	await vi.waitFor(() => {
		for (const feed of gtfs()) expect(feed.params.time_window).toBe('saturday_daytime');
		expect(gtfs()[0].params).not.toHaveProperty('representative_date');
		expect(gtfs()[0].params).not.toHaveProperty('date_range');
		expect(gtfs()[1].params.representative_date).toBe('20260919');
	});
});

test('days picked under new hours are days they measure, before the server answers for them', async () => {
	// The days route still answers for the weekday hours saved before.
	projectStore.config.sources.gtfs = [timetable({ time_window: 'saturday_daytime' })];
	const screen = await mount();
	await screen.getByRole('button', { name: 'Change' }).click();
	await screen.getByRole('textbox').fill('2026-09-16');
	await screen.getByRole('button', { name: 'Use these days' }).click();
	expect(gtfs()[0].params).toMatchObject({
		representative_date: '20260919', // the Saturday of that week
		date_range: ['20260914', '20260921']
	});

	await screen.getByRole('button', { name: 'Change' }).click();
	await screen.getByText('One day').click();
	await screen.getByRole('textbox').fill('2026-09-26'); // a Saturday
	await expect.element(screen.getByRole('button', { name: 'Use these days' })).toBeEnabled();
	await screen.getByRole('button', { name: 'Use these days' }).click();
	expect(gtfs()[0].params.representative_date).toBe('20260926');
	expect(gtfs()[0].params).not.toHaveProperty('date_range');
});

test('a single day the hours do not measure cannot be used', async () => {
	projectStore.config.sources.gtfs = [timetable()];
	const screen = await mount();
	await screen.getByRole('button', { name: 'Change' }).click();
	await screen.getByText('One day').click();
	await screen.getByRole('textbox').fill('2026-09-20'); // a Sunday
	await expect
		.element(screen.getByText(/is not one of the days these hours measure/))
		.toBeVisible();
	await expect.element(screen.getByRole('button', { name: 'Use these days' })).toBeDisabled();
});

test("the days route's refusal is shown, not a pick that never comes", async () => {
	days = async () => ({
		error: {
			code: 'gtfs_service_day_invalid',
			status: 422,
			title: 'These days or hours cannot be used',
			detail: 'Hours are HH:MM:SS with the end after the start.'
		},
		response: { status: 422 }
	});
	projectStore.config.sources.gtfs = [timetable()];
	const screen = await mount();
	await expect
		.element(screen.getByText('Hours are HH:MM:SS with the end after the start.'))
		.toBeVisible();
});

test('a check refused for its days says so on the card', async () => {
	download = async () => ({
		data: {
			state: 'failed',
			done_bytes: 0,
			total_bytes: null,
			feed: null,
			problem: 'gtfs_service_day_invalid'
		}
	});
	projectStore.config.sources.gtfs = [timetable()];
	const screen = await mount();
	await expect
		.element(screen.getByText('Its days or hours cannot be used: change them below.'))
		.toBeVisible();
});
