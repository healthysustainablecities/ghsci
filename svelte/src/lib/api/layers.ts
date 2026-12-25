// TanStack Query factories for the map's input layers: the layer manifest, and
// per-layer GeoJSON (lazy — only fetched while a layer is shown, since the
// rendering component mounts/unmounts per layer).
import type * as GeoJSON from 'geojson';
import { browser } from '$app/env';
import { createQuery, queryOptions, useQueryClient } from '@tanstack/svelte-query';
import { api, apiFetch } from '#lib/api/client.js';
import { lastFailure } from '#lib/api/lastFailure.svelte.js';
import { pollInterval } from '#lib/api/queryClient.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { apiProblemFromResponse, unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';
import type { RasterTileJson } from '#lib/map/valueRaster.js';

// These mirror the backend response models 1:1, so source them from the generated
// OpenAPI client (`components['schemas']`) rather than re-declaring them — that way
// they can't silently drift from the API. Field-level semantics live on the Pydantic
// models in `api/layers_service.py`. A layer entry carries only `choropleth_attribute`
// (which attribute it's a choropleth on); CLASSIFICATION is owned by the frontend
// (`#lib/choropleth/index.js`), computed client-side from the per-feature values.
export type LayerManifestEntry = components['schemas']['LayerManifestEntry'];
type LayersManifest = components['schemas']['LayersManifestResponse'];

export function layersManifestOptions(projectId: string) {
	return queryOptions({
		queryKey: queryKeys.layers(projectId),
		staleTime: 30_000,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/layers', {
					params: { path: { project_id: projectId } }
				})
			)
	});
}

/** The layer manifest: which layers exist, how to fetch + style each.
 *  Short stale time; invalidate `['layers', projectId]` after an apply. */
export function layersManifestQuery(projectId: () => string) {
	return createQuery(() => ({
		...layersManifestOptions(projectId()),
		enabled: browser && !!projectId(),
		// While any run holds the project DB the backend flags it — pipeline_running
		// for an apply (rebuilding the map) or compute_running for an indicator/report
		// run. Poll so the map / overlay refreshes automatically the moment it
		// finishes; stop (false) once no run is in flight.
		refetchInterval: pollInterval<LayersManifest>((data) =>
			data?.pipeline_running || data?.compute_running ? 2500 : false
		)
	}));
}

/** One layer's features as a GeoJSON FeatureCollection. `staleTime: Infinity` —
 *  curated geometry is immutable until the next apply (which bumps the manifest
 *  query key). Mounted only while the layer is visible → lazy by construction.
 *  Optional `enabled` gates the fetch on a caller predicate (e.g. /results only
 *  fetches grid_cell once the manifest confirms the layer exists, avoiding a
 *  premature 404); it shares the cache key with every other fetch of that layer. */
export function layerGeojsonQuery(
	projectId: () => string,
	typeSlug: () => string,
	enabled: () => boolean = () => true,
	generation: () => string | null = () => null
) {
	return createQuery(() => ({
		...layerGeojsonOptions(projectId(), typeSlug(), generation()),
		enabled: browser && !!projectId() && enabled()
	}));
}

export function layerGeojsonOptions(
	projectId: string,
	typeSlug: string,
	generation: string | null
) {
	return queryOptions({
		queryKey: queryKeys.layerGeojson(projectId, typeSlug, generation),
		staleTime: Infinity,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/layers/{type_slug}/geojson', {
					params: {
						path: { project_id: projectId, type_slug: typeSlug },
						query: { v: generation ?? undefined }
					}
				})
			) as GeoJSON.FeatureCollection
	});
}

/** A value raster's TileJSON (ADR 0027): its tiles, lattice and encoding. The URL
 *  names the raster file, so another file is another address and this never goes
 *  stale. Read by the layer that draws it, its legend and its hover, as one fetch.
 *
 *  `data` is always the current URL's, read from the cache: a query hands a new
 *  key's data over a task after the key changes, so its own `data` is still the
 *  last URL's for a moment, and a layer drawn from it would pair this URL with
 *  that raster's tiles and the new stops with its codes. Call during component
 *  init. */
export function useRasterTileJson(url: () => string | null): {
	readonly data: RasterTileJson | undefined;
	/** Asked for and not to be had. */
	readonly failed: boolean;
} {
	const queryClient = useQueryClient();
	const query = createQuery(() => ({
		queryKey: queryKeys.rasterTileJson(url()),
		enabled: browser && !!url(),
		staleTime: Infinity,
		queryFn: async (): Promise<RasterTileJson> => {
			const response = await apiFetch(url()!);
			if (!response.ok)
				throw await apiProblemFromResponse(response, 'Could not load the map layer.');
			return response.json();
		}
	}));
	const failure = lastFailure(query);
	return {
		get data() {
			// Read for reactivity: it changes when this URL's answer lands.
			void query.data;
			const current = url();
			return current
				? queryClient.getQueryData<RasterTileJson>(queryKeys.rasterTileJson(current))
				: undefined;
		},
		get failed() {
			return failure.current !== null;
		}
	};
}
