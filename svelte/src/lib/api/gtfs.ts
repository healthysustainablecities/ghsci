// GTFS feed discovery for the settings selector. Calls the read-only
// `GET /api/v1/catalog/gtfs-feeds?bbox=&provider=` endpoint with the project's
// region bbox; the chosen feed is downloaded at apply.
//
// The endpoint is intentionally NOT in the generated OpenAPI client (kept out to
// avoid regenerating the shared `schema.d.ts` while a concurrent feature owns it);
// it's typed here and called through a thin cast over the same `api` client, so
// it still shares auth/baseUrl and stays mockable in tests.
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { problemMessage } from '$lib/api/submit';

export type GtfsProvider = 'mobilitydatabase' | 'transitland';

export interface GtfsFeedCandidate {
	id: string;
	provider: GtfsProvider;
	name: string;
	operator?: string | null;
	location?: string | null;
	bbox?: [number, number, number, number] | null;
	license?: string | null;
	download_url?: string | null;
	match_quality?: 'verified' | 'weak_metadata' | 'rejected' | null;
	rejection_reason?: string | null;
}

export interface GtfsFeedsResponse {
	provider: GtfsProvider;
	feeds: GtfsFeedCandidate[];
}

export type GtfsPreflightStatus = 'ok' | 'warning' | 'error';

export interface GtfsPreflightSummary {
	feed_title?: string | null;
	agency_names: string[];
	service_start_date?: string | null;
	service_end_date?: string | null;
	active_service_count: number;
	active_trip_count: number;
	in_window_trip_count: number;
	stop_count: number;
	usable_stop_count: number;
	usable_stop_count_in_aoi: number;
	served_stop_count: number;
	served_stop_count_in_aoi: number;
	in_window_trip_count_in_aoi: number;
	route_types: number[];
	agencies: string[];
	direction_split_usable: boolean;
}

export interface GtfsPreflightResponse {
	status: GtfsPreflightStatus;
	errors: string[];
	warnings: string[];
	suggested_dates: string[];
	summary: GtfsPreflightSummary;
}

export interface GtfsPreflightRequest {
	source_path?: string;
	fetch?: { provider: string; feed_id: string; download_url?: string };
	representative_date: string;
	time_window?: string;
	route_types?: number[] | null;
	agency_ids?: string[] | null;
	interpolate_stop_times?: boolean;
	bbox?: [number, number, number, number];
}

export interface GtfsVerifiedDiscoveryRequest {
	provider: GtfsProvider;
	bbox: [number, number, number, number];
	representative_date: string;
	time_window?: string;
	country_code?: string | null;
	route_types?: number[] | null;
	agency_ids?: string[] | null;
	interpolate_stop_times?: boolean;
}

export interface GtfsVerifiedCandidate extends GtfsFeedCandidate {
	match_quality: 'verified' | 'weak_metadata' | 'rejected';
	rejection_reason?: string | null;
	preflight: GtfsPreflightResponse;
}

export interface GtfsRejectedCandidate extends GtfsFeedCandidate {
	rejection_reason: string;
}

export interface GtfsVerifiedDiscoveryResponse {
	provider: GtfsProvider;
	feeds: GtfsVerifiedCandidate[];
	rejected_count: number;
	rejection_reasons: Record<string, number>;
	rejected: GtfsRejectedCandidate[];
}

type RawGet = (
	path: string,
	opts: { params: { query: Record<string, string> } }
) => Promise<{ data?: unknown; error?: unknown }>;

type RawPost = (
	path: string,
	opts: { body: GtfsPreflightRequest | GtfsVerifiedDiscoveryRequest }
) => Promise<{ data?: unknown; error?: unknown }>;

/** Candidate feeds covering the region bbox. Disabled until a bbox is known
 *  (the project needs a resolved Region). 5-min cache; not retried so a
 *  provider error (e.g. Transitland without a key) surfaces immediately. */
export function gtfsFeedsQuery(
	bbox: () => [number, number, number, number] | undefined,
	provider: () => GtfsProvider
) {
	return createQuery(() => ({
		queryKey: ['gtfs-feeds', provider(), bbox()],
		enabled: browser && !!bbox(),
		staleTime: 5 * 60_000,
		retry: false,
		queryFn: async () => {
			const b = bbox()!;
			const { data, error } = await (api.GET as unknown as RawGet)('/api/v1/catalog/gtfs-feeds', {
				params: { query: { bbox: b.join(','), provider: provider() } }
			});
			if (error || !data) throw new Error(problemMessage(error));
			return data as GtfsFeedsResponse;
		}
	}));
}

export async function preflightGtfs(
	body: GtfsPreflightRequest
): Promise<GtfsPreflightResponse> {
	const { data, error } = await (api.POST as unknown as RawPost)('/api/v1/gtfs/preflight', {
		body
	});
	if (error || !data) throw new Error(problemMessage(error, 'GTFS preflight failed.'));
	return data as GtfsPreflightResponse;
}

export async function discoverVerifiedGtfs(
	body: GtfsVerifiedDiscoveryRequest
): Promise<GtfsVerifiedDiscoveryResponse> {
	const { data, error } = await (api.POST as unknown as RawPost)(
		'/api/v1/gtfs/discover-verified',
		{ body }
	);
	if (error || !data) throw new Error(problemMessage(error, 'Verified GTFS search failed.'));
	return data as GtfsVerifiedDiscoveryResponse;
}
