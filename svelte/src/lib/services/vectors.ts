import { api } from '$lib/api/client';

export interface VectorGeoJSONResult {
	data?: any; // GeoJSON from API response (uses auto-generated types)
	error?: string | null;
}

/**
 * Get GeoJSON data from a vector dataset on the server
 * @param path File path (can be filename or project-relative path)
 * @param signal Optional AbortSignal to cancel the request
 * @returns GeoJSON data or error
 */
export async function getVectorGeoJSON(
	path: string,
	signal?: AbortSignal
): Promise<VectorGeoJSONResult> {
	try {
		if (!path) {
			return { data: undefined, error: 'Path is required' };
		}

		// Check if already aborted
		if (signal?.aborted) {
			return { data: undefined, error: 'Request was cancelled' };
		}

		const res = await api.GET('/api/v1/vectors/geojson', {
			params: {
				query: {
					path
				}
			},
			signal
		});

		// Check if aborted after request
		if (signal?.aborted) {
			return { data: undefined, error: 'Request was cancelled' };
		}

		if (res.error) {
			return { data: undefined, error: res.error.message || 'Failed to get vector GeoJSON' };
		}

		return { data: res.data ?? undefined, error: null };
	} catch (e) {
		// Don't treat abort as an error
		if (signal?.aborted || (e instanceof Error && e.name === 'AbortError')) {
			return { data: undefined, error: 'Request was cancelled' };
		}
		return {
			data: undefined,
			error: e instanceof Error ? e.message : 'Failed to get vector GeoJSON'
		};
	}
}

/**
 * Fetch vector file from server by path using auto-generated API client
 * Reusable function for components that need to load vector files from server
 * @param path File path (can be filename or project-relative path)
 * @param signal Optional AbortSignal to cancel the request
 * @returns GeoJSON data or error
 */
export async function fetchVectorFileByPath(
	path: string,
	signal?: AbortSignal
): Promise<VectorGeoJSONResult> {
	try {
		if (!path) {
			return { data: undefined, error: 'Path is required' };
		}

		// Check if already aborted
		if (signal?.aborted) {
			return { data: undefined, error: 'Request was cancelled' };
		}

		const res = await api.GET('/api/v1/vectors/geojson', {
			params: {
				query: {
					path
				}
			},
			signal
		});

		// Check if aborted after request
		if (signal?.aborted) {
			return { data: undefined, error: 'Request was cancelled' };
		}

		if (res.error) {
			return {
				data: undefined,
				error: res.error.detail?.[0]?.msg || 'Failed to get vector GeoJSON'
			};
		}

		return { data: res.data ?? undefined, error: null };
	} catch (e) {
		// Don't treat abort as an error
		if (signal?.aborted || (e instanceof Error && e.name === 'AbortError')) {
			return { data: undefined, error: 'Request was cancelled' };
		}
		return {
			data: undefined,
			error: e instanceof Error ? e.message : 'Failed to get vector GeoJSON'
		};
	}
}
