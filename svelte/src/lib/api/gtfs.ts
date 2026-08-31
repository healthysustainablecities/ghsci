// GTFS feed discovery + preflight for the settings selector.
//
// Preflight and verified discovery are fully typed by the generated schema
// (requests AND responses are backend Pydantic models) — the old hand-written
// mirrors and the `RawPost` cast are gone; drift now fails `npm run check`
// instead of shipping. The one remaining local pair (`GtfsFeedCandidate`,
// `GtfsFeedsResponse`) types `GET /api/v1/catalog/gtfs-feeds`, whose backend
// returns a raw etagged `Response` the OpenAPI document cannot type yet.
import { api } from '$lib/api/client';
import type { components } from './schema';
import { problemMessage } from '$lib/api/submit';

export type GtfsProvider = 'mobilitydatabase' | 'transitland';

export interface GtfsFeedCandidate {
	id: string;
	provider: GtfsProvider;
	name: string;
	operator?: string | null;
	location?: string | null;
	// number[] (not a 4-tuple): matches the generated JSON-schema shape so the
	// verified candidates (generated types) stay assignable to this base.
	bbox?: number[] | null;
	license?: string | null;
	download_url?: string | null;
	match_quality?: 'verified' | 'weak_metadata' | 'rejected' | null;
	rejection_reason?: string | null;
}

export interface GtfsFeedsResponse {
	provider: GtfsProvider;
	feeds: GtfsFeedCandidate[];
}

// Aliases over the generated schema — a server field change reaches every
// consumer through `npm run check` (the drift `inviteTable.ts` documents).
export type GtfsPreflightResponse = components['schemas']['GtfsPreflightResult'];
export type GtfsPreflightStatus = GtfsPreflightResponse['status'];
export type GtfsPreflightSummary = components['schemas']['GtfsPreflightSummary'];

// The time-of-day band the headway is measured within: a named TCQSM bucket, or
// an explicit band for anything TCQSM does not name. Aliased from the GENERATED
// body so the literal vocabulary cannot drift from the backend union — the old
// hand-written `string | {…}` was already looser than the server accepted.
export type TimeWindow = components['schemas']['GtfsPreflightBody']['time_window'];

/** The GTFS `calendar.txt` weekday column names, Monday-first so `DAY_NAMES[i]` indexes
 * by the same convention as the backend's `DAYS_OF_WEEK`. */
const DAY_NAMES = [
	'monday',
	'tuesday',
	'wednesday',
	'thursday',
	'friday',
	'saturday',
	'sunday'
] as const;

/** Monday–Friday. DERIVED, not a second hand-typed list — the backend does exactly this
 * (`WEEKDAYS = DAYS_OF_WEEK[:5]`), and two literal arrays are two things to keep in step. */
const WEEKDAYS = DAY_NAMES.slice(0, 5);

/** The TCQSM buckets the backend accepts by name (`TCQSMTimeWindow`). Anything else must
 * be an explicit band — the vocabulary holds standards, not one project's numbers. */
export const TCQSM_TIME_WINDOWS = [
	'weekday_am_peak',
	'weekday_midday',
	'weekday_pm_peak',
	'weekday_evening',
	'weekday_night',
	'saturday_daytime',
	'sunday_daytime'
] as const;

/** Seconds past midnight, or `null` if the string is not a GTFS time.
 *
 * A faithful mirror of gtfs-kit's `timestr_to_seconds` — `x.split(':')` into exactly
 * three integer parts — which is what the BACKEND validator uses and what the headway
 * engine reads. The backend is authoritative; this exists only so the settings UI does
 * not report a window as fine and then 422 on Apply. Keep the two in step. */
function gtfsSeconds(value: string): number | null {
	const parts = value.split(':');
	if (parts.length !== 3) return null;
	const nums = parts.map((p) => (/^\s*[+-]?\d+\s*$/.test(p) ? Number(p) : NaN));
	if (nums.some((n) => !Number.isFinite(n))) return null;
	return nums[0] * 3600 + nums[1] * 60 + nums[2];
}

/** The days each TCQSM bucket implies — a mirror of the backend's `_TCQSM_DAYS`. A bucket
 * is day-scoped by construction ("Saturday daytime" means Saturday), so the day comes from
 * the standard. An explicit band names no day and defaults to weekdays.
 *
 * `satisfies` (not a plain annotation) so the keys stay EXACTLY the TCQSM buckets: a name
 * offered by the picker but missing here, or a typo'd key, is a compile error rather than
 * a silent fall-through to weekdays. An annotation would erase the literal keys and break
 * the lookup below. */
const PRESET_DAYS = {
	weekday_am_peak: WEEKDAYS,
	weekday_midday: WEEKDAYS,
	weekday_pm_peak: WEEKDAYS,
	weekday_evening: WEEKDAYS,
	weekday_night: WEEKDAYS,
	saturday_daytime: ['saturday'],
	sunday_daytime: ['sunday']
} satisfies Record<(typeof TCQSM_TIME_WINDOWS)[number], readonly string[]>;

/** The days an analysis covers — the explicit override, else what the window implies.
 * Mirrors the backend's `resolve_service_days`. */
export function resolveServiceDays(
	timeWindow: unknown,
	serviceDays: readonly string[] | null | undefined
): readonly string[] {
	if (serviceDays && serviceDays.length) return serviceDays;
	if (typeof timeWindow === 'string' && timeWindow in PRESET_DAYS)
		return PRESET_DAYS[timeWindow as keyof typeof PRESET_DAYS];
	return WEEKDAYS; // an explicit band, or an unknown name (rejected elsewhere)
}

/** Whether `representative_date` (YYYYMMDD) falls on a day the analysis actually covers.
 *
 * Mirrors the backend cross-field validator. Without it the sidebar reported "Configured."
 * for a Saturday window with a Wednesday date — which Apply 422s. (The per-feed preflight
 * badge does catch it; this stops the two from contradicting each other.) */
export function representativeDateIsAnalysed(
	representativeDate: unknown,
	timeWindow: unknown,
	serviceDays: readonly string[] | null | undefined
): boolean {
	if (typeof representativeDate !== 'string' || !/^\d{8}$/.test(representativeDate)) return false;
	const y = Number(representativeDate.slice(0, 4));
	const m = Number(representativeDate.slice(4, 6));
	const d = Number(representativeDate.slice(6, 8));
	const date = new Date(Date.UTC(y, m - 1, d));
	if (Number.isNaN(date.getTime())) return false;
	// getUTCDay(): Sunday=0 .. Saturday=6. DAY_NAMES is Monday-first.
	const day = DAY_NAMES[(date.getUTCDay() + 6) % 7];
	return resolveServiceDays(timeWindow, serviceDays).includes(day);
}

/** Whether a `time_window` is USABLE — i.e. whether the BACKEND will accept it.
 *
 * A weaker check here is not a cosmetic bug: readiness said "Configured." and the feed
 * badge stayed green for `{start:'06:3'}`, `{start:'0730'}`, a ZERO-WIDTH band, a WRAPPED
 * band (22:00->06:00 — the very bug the backend validator was added to reject), and even a
 * bogus preset name. Apply 422'd on every one of them. Mirror the backend's three rules:
 *
 *  - OMITTED is valid (the backend defaults to `weekday_am_peak`).
 *  - A NAME must be a real TCQSM bucket.
 *  - A BAND must parse as HH:MM:SS on both bounds AND run forwards — a wrap-around is
 *    rejected because gtfs-kit matches nothing for one, giving every stop a null headway. */
export function timeWindowIsValid(value: unknown): boolean {
	if (value === undefined || value === null) return true; // omitted -> backend default
	if (typeof value === 'string') {
		return (TCQSM_TIME_WINDOWS as readonly string[]).includes(value);
	}
	if (typeof value !== 'object') return false;
	const w = value as { start?: unknown; end?: unknown };
	if (typeof w.start !== 'string' || typeof w.end !== 'string') return false;
	const start = gtfsSeconds(w.start);
	const end = gtfsSeconds(w.end);
	return start !== null && end !== null && end > start;
}

export type GtfsPreflightRequest = components['schemas']['GtfsPreflightBody'];
export type GtfsVerifiedDiscoveryRequest = components['schemas']['GtfsVerifiedDiscoveryBody'];
export type GtfsVerifiedCandidate = components['schemas']['GtfsVerifiedCandidate'];
export type GtfsRejectedCandidate = components['schemas']['GtfsRejectedCandidate'];
export type GtfsVerifiedDiscoveryResponse = components['schemas']['GtfsVerifiedDiscoveryResponse'];

export async function preflightGtfs(body: GtfsPreflightRequest): Promise<GtfsPreflightResponse> {
	const { data, error } = await api.POST('/api/v1/gtfs/preflight', { body });
	if (error || !data) throw new Error(problemMessage(error, 'GTFS preflight failed.'));
	return data;
}

/** Verified feed discovery. Downloads and preflights every candidate server-side,
 *  so it runs for tens of seconds — pass a `signal` so the caller can abandon it. */
export async function discoverVerifiedGtfs(
	body: GtfsVerifiedDiscoveryRequest,
	signal?: AbortSignal
): Promise<GtfsVerifiedDiscoveryResponse> {
	const { data, error } = await api.POST('/api/v1/gtfs/discover-verified', {
		body,
		signal
	});
	if (error || !data) throw new Error(problemMessage(error, 'Verified GTFS search failed.'));
	// Identical generated type on both sides; svelte-check occasionally
	// materializes them as two same-shaped module identities at this return
	// (tuple member vs its widened twin). Assert to the alias — the runtime
	// value IS the schema's own response.
	return data as GtfsVerifiedDiscoveryResponse;
}
