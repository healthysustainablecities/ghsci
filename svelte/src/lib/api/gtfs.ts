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
}

export interface GtfsFeedsResponse {
	provider: GtfsProvider;
	feeds: GtfsFeedCandidate[];
}

type RawGet = (
	path: string,
	opts: { params: { query: Record<string, string> } }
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
