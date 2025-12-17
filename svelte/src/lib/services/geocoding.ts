import { api } from '$lib/api/client';
import type { components } from '$lib/types/api';
import type { Feature } from 'geojson';

type SearchResponse = components['schemas']['SearchResponse'];
type SearchItem = components['schemas']['SearchItem'];

export interface SearchPlacesOptions {
	query: string;
	limit?: number;
	countrycodes?: string;
	signal?: AbortSignal;
}

export interface SearchPlacesResult {
	data: SearchResponse | null;
	error: string | null;
}

export interface PlaceDetailsResult {
	data: Feature | null;
	error: string | null;
}

/**
 * Search for places using the geocoding API
 * @param options Search options including query, limit, and country codes
 * @returns Search results with places or error
 */
export async function searchPlaces(options: SearchPlacesOptions): Promise<SearchPlacesResult> {
	const { query, limit = 5, countrycodes, signal } = options;

	try {
		if (!query || query.trim().length < 3) {
			return { data: null, error: 'Query must be at least 3 characters' };
		}

		// Check if already aborted
		if (signal?.aborted) {
			return { data: null, error: 'Request was cancelled' };
		}

		const params: Record<string, string | number> = {
			q: query.trim(),
			limit: Math.min(limit, 10)
		};

		if (countrycodes) {
			params.countrycodes = countrycodes;
		}

		const res = await api.GET('/api/v1/geocoding/search', {
			params: { query: params },
			signal
		});

		// Check if aborted after request
		if (signal?.aborted) {
			return { data: null, error: 'Request was cancelled' };
		}

		if (res.error) {
			return { data: null, error: res.error.message || 'Failed to search places' };
		}

		return { data: res.data ?? null, error: null };
	} catch (e) {
		// Don't treat abort as an error
		if (signal?.aborted || (e instanceof Error && e.name === 'AbortError')) {
			return { data: null, error: 'Request was cancelled' };
		}
		return { data: null, error: e instanceof Error ? e.message : 'Failed to search places' };
	}
}

/**
 * Get detailed information about a place including polygon geometry
 * @param osmId OpenStreetMap ID of the place
 * @param signal Optional AbortSignal to cancel the request
 * @returns Place details with geometry or error
 */
export async function getPlaceDetails(
	prefixedId: string,
	signal?: AbortSignal
): Promise<PlaceDetailsResult> {
	try {
		if (!prefixedId) {
			return { data: null, error: 'Prefixed ID is required' };
		}

		// Check if already aborted
		if (signal?.aborted) {
			return { data: null, error: 'Request was cancelled' };
		}

		const res = await api.GET('/api/v1/geocoding/details/{prefixed_id}', {
			params: { path: { prefixed_id: prefixedId } },
			signal
		});

		// Check if aborted after request
		if (signal?.aborted) {
			return { data: null, error: 'Request was cancelled' };
		}

		if (res.error) {
			return { data: null, error: res.error.message || 'Failed to get place details' };
		}

		// Backend returns raw GeoJSON Feature
		return { data: (res.data as Feature) ?? null, error: null };
	} catch (e) {
		// Don't treat abort as an error
		if (signal?.aborted || (e instanceof Error && e.name === 'AbortError')) {
			return { data: null, error: 'Request was cancelled' };
		}
		return {
			data: null,
			error: e instanceof Error ? e.message : 'Failed to get place details'
		};
	}
}
