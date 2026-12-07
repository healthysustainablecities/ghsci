// TanStack Query factories for the map's input layers: the layer manifest, and
// per-layer GeoJSON (lazy — only fetched while a layer is shown, since the
// rendering component mounts/unmounts per layer).
import type * as GeoJSON from 'geojson';
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';
import { decodeRaster } from '#lib/components/layers/raster.js';

// These mirror the backend response models 1:1, so source them from the generated
// OpenAPI client (`components['schemas']`) rather than re-declaring them — that way
// they can't silently drift from the API. Field-level semantics live on the Pydantic
// models in `api/layers_service.py`. A layer entry carries only `choropleth_attribute`
// (which attribute it's a choropleth on); CLASSIFICATION is owned by the frontend
// (`#lib/choropleth/index.js`), computed client-side from the per-feature values.
export type LayerManifestEntry = components['schemas']['LayerManifestEntry'];

/** The layer manifest: which layers exist, how to fetch + style each.
 *  Short stale time; invalidate `['layers', projectId]` after an apply. */
export function layersManifestQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: queryKeys.layers(projectId()),
		enabled: browser && !!projectId(),
		staleTime: 30_000,
		// While any run holds the project DB the backend flags it — pipeline_running
		// for an apply (rebuilding the map) or compute_running for an indicator/report
		// run. Poll so the map / overlay refreshes automatically the moment it
		// finishes; stop (false) once no run is in flight.
		refetchInterval: (query) =>
			query.state.data?.pipeline_running || query.state.data?.compute_running ? 2500 : false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/layers', {
					params: { path: { project_id: projectId() } }
				})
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
		queryKey: queryKeys.layerGeojson(projectId(), typeSlug(), generation()),
		enabled: browser && !!projectId() && enabled(),
		staleTime: Infinity,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/layers/{type_slug}/geojson', {
					params: {
						path: { project_id: projectId(), type_slug: typeSlug() },
						query: { v: generation() ?? undefined }
					}
				})
			) as GeoJSON.FeatureCollection
	}));
}

/** One band of a raster layer, whole (`LayerManifestEntry.raster_url`, which names
 *  the layer's file: another file is another address, so this never goes stale). */
export function layerRasterQuery(url: () => string | null) {
	return createQuery(() => {
		const address = url();
		const parsed = address ? new URL(address, 'http://local') : null;
		const [, project_id, , type_slug] = parsed?.pathname.split('/').slice(3) ?? [];
		return {
			queryKey: ['layer-raster', address],
			enabled: browser && !!address,
			staleTime: Infinity,
			// Decoded once per answer, for the picture, the legend and the pointer.
			select: decodeRaster,
			queryFn: async () =>
				unwrap(
					await api.GET('/api/v1/projects/{project_id}/layers/{type_slug}/raster', {
						params: {
							path: { project_id, type_slug },
							query: { v: parsed?.searchParams.get('v') ?? undefined }
						}
					})
				)
		};
	});
}

/** Terminal run statuses — once reached, polling stops. */
