// Public transport settings: the catalogue's timetables for the study area, each
// one's quick check, the days and hours, and the download when one is added.
// Every call is project-scoped: the server owns the feed URLs and the study area.
import { api } from '#lib/api/client.js';
import type { components } from './schema';
import { unwrap } from '#lib/api/submit.js';
import * as m from '#lib/paraglide/messages.js';
import { getLocale } from '#lib/paraglide/runtime.js';

// The shapes the calls below return (generated from the API's models).
export type GtfsCandidates = Awaited<ReturnType<typeof fetchCandidates>>;
export type Candidate = GtfsCandidates['feeds'][number];
export type QuickCheck = Awaited<ReturnType<typeof fetchCheck>>;
export type GtfsDays = Awaited<ReturnType<typeof fetchDays>>;
export type GtfsDownload = Awaited<ReturnType<typeof fetchDownload>>;
export type FullCheck = NonNullable<GtfsDownload['feed']>;
export type Dataset = Awaited<ReturnType<typeof fetchDatasets>>['datasets'][number];

/** The TCQSM buckets the backend accepts by name (`TCQSMTimeWindow`). */
export const TCQSM_TIME_WINDOWS = [
	'weekday_am_peak',
	'weekday_midday',
	'weekday_pm_peak',
	'weekday_evening',
	'weekday_night',
	'saturday_daytime',
	'sunday_daytime'
] as const;

/** A named TCQSM bucket, or an explicit band (GTFS times, `>24:00` past midnight). */
export type TimeWindow = (typeof TCQSM_TIME_WINDOWS)[number] | { start: string; end: string };

/** A band time as the backend reads it (GTFS `Time`): `HH:MM:SS`, hours past 23
 *  for after midnight, a one-digit hour padded; null when it is not one. */
export function bandTime(text: string): string | null {
	const time = /^\d:[0-5]\d:[0-5]\d$/.test(text.trim()) ? `0${text.trim()}` : text.trim();
	return /^\d{2,}:[0-5]\d:[0-5]\d$/.test(time) ? time : null;
}

function seconds(time: string): number {
	const [h, m, s] = time.split(':').map(Number);
	return h * 3600 + m * 60 + s;
}

/** What is wrong with a band, or null: a time that is not `HH:MM:SS`, or an end
 *  not after the start (a band past midnight is written 22:00:00–30:00:00). */
export function bandProblem(start: string, end: string): 'time' | 'order' | null {
	const from = bandTime(start);
	const to = bandTime(end);
	if (!from || !to) return 'time';
	return seconds(to) > seconds(from) ? null : 'order';
}

/** The weekdays a window measures when no `service_days` are set: a TCQSM
 *  bucket's own day, Monday to Friday otherwise (`time_window_to_days`). */
export function windowDays(window: TimeWindow): readonly string[] {
	if (window === 'saturday_daytime') return ['saturday'];
	if (window === 'sunday_daytime') return ['sunday'];
	return ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'];
}

const project = (projectId: string) => ({ path: { project_id: projectId } });

export async function fetchCandidates(projectId: string, q: string, signal?: AbortSignal) {
	return unwrap(
		await api.GET('/api/v1/projects/{project_id}/gtfs/candidates', {
			params: { ...project(projectId), query: q ? { q } : {} },
			signal
		})
	);
}

// At most four checks in flight: the server's own limit (it answers 503 past it).
let checking = 0;
const queue: (() => void)[] = [];

async function limited<T>(task: () => Promise<T>): Promise<T> {
	while (checking >= 4) await new Promise<void>((go) => queue.push(go));
	checking++;
	try {
		return await task();
	} finally {
		checking--;
		queue.shift()?.();
	}
}

export function fetchCheck(projectId: string, feedId: string, signal?: AbortSignal) {
	return limited(async () =>
		unwrap(
			await api.GET('/api/v1/projects/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}', {
				params: { path: { project_id: projectId, feed_id: feedId } },
				signal
			})
		)
	);
}

export async function fetchDatasets(projectId: string, feedId: string, signal?: AbortSignal) {
	return unwrap(
		await api.GET('/api/v1/projects/{project_id}/gtfs/feeds/mobilitydatabase/{feed_id}/datasets', {
			params: { path: { project_id: projectId, feed_id: feedId } },
			signal
		})
	);
}

export async function fetchDays(projectId: string, signal?: AbortSignal) {
	return unwrap(
		await api.GET('/api/v1/projects/{project_id}/gtfs/days', { params: project(projectId), signal })
	);
}

export async function startDownload(
	projectId: string,
	body: components['schemas']['GtfsDownloadBody']
) {
	return unwrap(
		await api.POST('/api/v1/projects/{project_id}/gtfs/downloads', {
			params: project(projectId),
			body
		})
	);
}

export async function fetchDownload(projectId: string, downloadId: string, signal?: AbortSignal) {
	return unwrap(
		await api.GET('/api/v1/projects/{project_id}/gtfs/downloads/{download_id}', {
			params: { path: { project_id: projectId, download_id: downloadId } },
			signal
		})
	);
}

/** The longest link the server keeps (`GtfsFetchSpec.url`). */
const LONGEST_LINK = 2048;

/** What a pasted link is stored as: the browser's reading of it (`new URL`), when
 * the server's rule for a link takes that reading; `null` otherwise. The rule is
 * `GtfsFetchSpec`'s: https, a host, no name or password, no port but 443 (which
 * the reading drops), at most 2,048 characters. The reading is the link written
 * out in full (`https://host/path`), in which Python's `urlsplit` finds these same
 * parts, so both sides decide alike (the cases in `tests/fixtures/gtfs_links.json`
 * are checked on both). Never the text as typed: the browser repairs
 * `https:/host` or `https://@host`, which the server refuses, and the draft would
 * then never save. */
export function storedLink(typed: string): string | null {
	let link: URL;
	try {
		link = new URL(typed);
	} catch {
		return null;
	}
	const fetchable =
		link.protocol === 'https:' &&
		!!link.hostname &&
		!link.username &&
		!link.password &&
		!link.port &&
		link.href.length <= LONGEST_LINK;
	return fetchable ? link.href : null;
}

/** What a stored link is kept as in the timetable's citations: its address with
 * no query (which may carry a key). */
export function linkCitation(link: string): string {
	const url = new URL(link);
	return `${url.origin}${url.pathname}`;
}

/** The rows that are the same network as an earlier row, and that row's operator:
 *  the same `stops.txt` (equal CRC, read free from the zip directory), or at least
 *  80 % of its stops in the area are the earlier row's (4-decimal coordinates). */
export function sameNetworks(
	rows: readonly Candidate[],
	checks: ReadonlyMap<string, QuickCheck>
): Map<string, string> {
	const twins = new Map<string, string>();
	const earlier: { operator: string; crc: number | null; stops: Set<string> }[] = [];
	for (const row of rows) {
		const check = checks.get(row.feed_id);
		if (!check) continue;
		const stops = stopKeys(check);
		const twin = earlier.find(
			(e) =>
				(check.stops_crc != null && check.stops_crc === e.crc) ||
				(stops.size > 0 && share(stops, e.stops) >= 0.8)
		);
		if (twin) twins.set(row.feed_id, twin.operator);
		else earlier.push({ operator: row.operator, crc: check.stops_crc, stops });
	}
	return twins;
}

function stopKeys(check: QuickCheck): Set<string> {
	const features = (check.stops?.features ?? []) as {
		geometry: { coordinates: [number, number] };
	}[];
	return new Set(features.map((f) => f.geometry.coordinates.map((c) => c.toFixed(4)).join()));
}

function share(a: Set<string>, b: Set<string>): number {
	let inside = 0;
	for (const key of a) if (b.has(key)) inside++;
	return inside / a.size;
}

/** A GTFS `YYYYMMDD` date as a local calendar date. */
export function gtfsDate(text: string): Date {
	return new Date(Number(text.slice(0, 4)), Number(text.slice(4, 6)) - 1, Number(text.slice(6, 8)));
}

const DAY = 86_400_000;

/** Whole days from `today` to a GTFS date (negative once it has passed). */
export function daysUntil(text: string, today: Date = new Date()): number {
	const start = new Date(today.getFullYear(), today.getMonth(), today.getDate());
	return Math.round((gtfsDate(text).getTime() - start.getTime()) / DAY);
}

/** "14 Sep – 19 Oct 2026", in the UI locale. */
export function formatSpan(start: string, end: string): string {
	return new Intl.DateTimeFormat(getLocale(), {
		day: 'numeric',
		month: 'short',
		year: 'numeric'
	}).formatRange(gtfsDate(start), gtfsDate(end));
}

/** A GTFS date in the UI locale ("19 Oct 2026"). */
export function formatGtfsDate(text: string): string {
	return gtfsDate(text).toLocaleDateString(getLocale(), {
		day: 'numeric',
		month: 'short',
		year: 'numeric'
	});
}

/** The mode a `route_type` stands for, the extended (Google HVT) codes by hundreds. */
export type Mode =
	'metro' | 'tram' | 'rail' | 'bus' | 'trolleybus' | 'ferry' | 'cable' | 'funicular' | 'other';

const BASIC: Record<number, Mode> = {
	0: 'tram',
	1: 'metro',
	2: 'rail',
	3: 'bus',
	4: 'ferry',
	5: 'cable',
	6: 'cable',
	7: 'funicular',
	11: 'trolleybus',
	12: 'rail'
};
const EXTENDED: Record<number, Mode> = {
	1: 'rail',
	2: 'bus',
	3: 'rail',
	4: 'metro',
	5: 'metro',
	6: 'metro',
	7: 'bus',
	8: 'trolleybus',
	9: 'tram',
	10: 'ferry',
	12: 'ferry',
	13: 'cable',
	14: 'funicular'
};
/** The extended codes whose mode is not their hundred's: 405, the monorail, as 12. */
const EXTENDED_OWN: Record<number, Mode> = { 405: BASIC[12] };
const ORDER: Mode[] = [
	'metro',
	'tram',
	'rail',
	'bus',
	'trolleybus',
	'ferry',
	'cable',
	'funicular',
	'other'
];

/** The modes of a feed's `route_type`s, once each, metro first. */
export function modesOf(routeTypes: readonly number[]): Mode[] {
	const modes = new Set(
		routeTypes.map(
			(t) => (t < 100 ? BASIC[t] : (EXTENDED_OWN[t] ?? EXTENDED[Math.floor(t / 100)])) ?? 'other'
		)
	);
	return ORDER.filter((mode) => modes.has(mode));
}

const MODE_NAMES: Record<Mode, () => string> = {
	metro: m.gtfs_mode_metro,
	tram: m.gtfs_mode_tram,
	rail: m.gtfs_mode_rail,
	bus: m.gtfs_mode_bus,
	trolleybus: m.gtfs_mode_trolleybus,
	ferry: m.gtfs_mode_ferry,
	cable: m.gtfs_mode_cable,
	funicular: m.gtfs_mode_funicular,
	other: m.gtfs_mode_other
};

/** "Metro, tram, bus": the modes in words, the first capitalised. */
export function modeList(routeTypes: readonly number[]): string {
	const text = modesOf(routeTypes)
		.map((mode) => MODE_NAMES[mode]())
		.join(', ');
	return text.charAt(0).toLocaleUpperCase(getLocale()) + text.slice(1);
}

/** The weekday name (`monday` …) of a GTFS date. */
export function weekdayOf(text: string): string {
	return WEEKDAY_NAMES[gtfsDate(text).getDay()];
}

const WEEKDAY_NAMES = [
	'sunday',
	'monday',
	'tuesday',
	'wednesday',
	'thursday',
	'friday',
	'saturday'
];

/** The analysed days of a set of days, in the UI locale: one date, or the first
 *  and last analysed day of an end-exclusive `date_range` ("14 – 18 Sep 2026"). */
export function formatPicked(
	dates: { representative_date: string; date_range?: readonly string[] | null },
	analysed: readonly string[]
): string {
	if (!dates.date_range) return formatGtfsDate(dates.representative_date);
	// The first and last analysed day, in order (the representative date may be
	// any of them).
	const [start, end] = dates.date_range.map(gtfsDate);
	const days: Date[] = [];
	for (let day = new Date(start); day < end; day.setDate(day.getDate() + 1)) {
		if (analysed.includes(WEEKDAY_NAMES[day.getDay()])) days.push(new Date(day));
	}
	if (!days.length) return formatGtfsDate(dates.representative_date);
	return new Intl.DateTimeFormat(getLocale(), {
		day: 'numeric',
		month: 'short',
		year: 'numeric'
	}).formatRange(days[0], days[days.length - 1]);
}

/** Whether some measured day of a full check falls outside its timetable's
 *  service span: those days are left out of the stop's coverage (absence of data). */
export function outsideService(facts: {
	service: { start: string; end: string } | null;
	date_range?: readonly string[] | null;
}): boolean {
	if (!facts.service || !facts.date_range) return false;
	const last = gtfsDate(facts.date_range[1]);
	last.setDate(last.getDate() - 1);
	return facts.service.start > facts.date_range[0] || facts.service.end < ymd(last);
}

function ymd(day: Date): string {
	return `${day.getFullYear()}${String(day.getMonth() + 1).padStart(2, '0')}${String(day.getDate()).padStart(2, '0')}`;
}

/** The Monday-start week holding `day` (YYYYMMDD) as GTFS days: its range
 *  end-exclusive, its representative date the first analysed day. */
export function weekOf(
	day: string,
	analysed: readonly string[]
): { representative_date: string; date_range: [string, string] } {
	const date = gtfsDate(day);
	const monday = new Date(
		date.getFullYear(),
		date.getMonth(),
		date.getDate() - ((date.getDay() + 6) % 7)
	);
	const at = (offset: number) =>
		new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() + offset);
	const order = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'];
	const first = Math.max(0, Math.min(...analysed.map((name) => order.indexOf(name))));
	return {
		representative_date: ymd(at(Number.isFinite(first) ? first : 0)),
		date_range: [ymd(monday), ymd(at(7))]
	};
}

/** Days of `year` a service span covers (`YYYYMMDD` ends, inclusive). */
function daysIn(start: string, end: string, year: number): number {
	const from = Math.max(gtfsDate(start).getTime(), new Date(year, 0, 1).getTime());
	const to = Math.min(gtfsDate(end).getTime(), new Date(year, 11, 31).getTime());
	return to < from ? 0 : Math.round((to - from) / DAY) + 1;
}

/** Whether a copy's service runs at all in `year`. */
export function coversYear(service: { start: string; end: string } | null, year: number): boolean {
	return !!service && daysIn(service.start, service.end, year) > 0;
}

/** The copy that runs most in `year` (the newest on a tie), or `null`. */
export function copyForYear(datasets: readonly Dataset[], year: number): Dataset | null {
	let best: Dataset | null = null;
	let most = 0;
	for (const copy of datasets) {
		if (!copy.service_start || !copy.service_end) continue;
		const days = daysIn(copy.service_start, copy.service_end, year);
		if (days > most) [best, most] = [copy, days];
	}
	return best;
}
