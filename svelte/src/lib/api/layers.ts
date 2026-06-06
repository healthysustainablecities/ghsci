// TanStack Query factories for the Explore map: the layer manifest, the region
// bbox (for the initial fit), and per-layer GeoJSON (lazy — only fetched while a
// layer is toggled on, since the rendering component mounts/unmounts per layer).
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { problemMessage } from '$lib/api/submit';

function unwrap<T>(result: { data?: T; error?: unknown }): T {
	if (result.error || result.data == null) throw new Error(problemMessage(result.error));
	return result.data;
}

export type LayerTransport = 'geojson' | 'mvt' | 'raster';

export type LayerManifestEntry = {
	type_slug: string;
	name: string;
	transport: LayerTransport;
	count: number;
	render_as: string;
	color: string;
	z_index: number;
	minzoom: number;
	cluster: boolean;
	default_visible: boolean;
	scenario_aware: boolean;
	geojson_url: string | null;
	tile_url_template: string | null;
};

export type LayersManifest = {
	project_id: string;
	scenario_id: string | null;
	version: string | null;
	has_data: boolean;
	/** True while an apply is in flight for this project: the worker owns the
	 *  project DB exclusively, so the API can't read layers (geojson/tiles 409).
	 *  The Explore view shows a "building…" state and polls until it clears. */
	pipeline_running: boolean;
	layers: LayerManifestEntry[];
};

/** The Explore layer manifest: which layers exist, how to fetch + style each.
 *  Short stale time; invalidate `['layers', projectId]` after an apply. */
export function layersManifestQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: ['layers', projectId()],
		enabled: browser && !!projectId(),
		staleTime: 30_000,
		// While an apply runs the backend returns pipeline_running=true (and no
		// layers); poll so the map appears automatically the moment it finishes.
		// Stops polling (false) once the run is terminal.
		refetchInterval: (query) =>
			(query.state.data as LayersManifest | undefined)?.pipeline_running ? 2500 : false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/layers', {
					params: { path: { project_id: projectId() } }
				})
			) as LayersManifest
	}));
}

/** The project region's bbox (geometry omitted) — drives the map's initial fit. */
export function regionBboxQuery(projectId: () => string) {
	return createQuery(() => ({
		queryKey: ['region-bbox', projectId()],
		enabled: browser && !!projectId(),
		staleTime: Infinity,
		queryFn: async () => {
			const region = unwrap(
				await api.GET('/api/v1/projects/{project_id}/region', {
					params: {
						path: { project_id: projectId() },
						query: { include_geometry: false }
					}
				})
			) as { bbox: [number, number, number, number] };
			return region.bbox;
		}
	}));
}

/** One layer's features as a GeoJSON FeatureCollection. `staleTime: Infinity` —
 *  curated geometry is immutable until the next apply (which bumps the manifest
 *  query key). Mounted only while the layer is visible → lazy by construction. */
export function layerGeojsonQuery(projectId: () => string, typeSlug: () => string) {
	return createQuery(() => ({
		queryKey: ['layer-geojson', projectId(), typeSlug()],
		enabled: browser && !!projectId(),
		staleTime: Infinity,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/layers/{type_slug}/geojson', {
					params: { path: { project_id: projectId(), type_slug: typeSlug() } }
				})
			) as GeoJSON.FeatureCollection
	}));
}
