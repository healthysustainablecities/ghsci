// TanStack Query factories for the Explore map: the layer manifest, the region
// bbox (for the initial fit), and per-layer GeoJSON (lazy — only fetched while a
// layer is toggled on, since the rendering component mounts/unmounts per layer).
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { problemMessage, unwrap } from '$lib/api/submit';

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

/** Server-computed map-freshness verdict (see the backend `data_state` field).
 *  The client renders it and auto-builds only on `empty`/`stale`. */
export type DataState = 'building' | 'empty' | 'incomplete' | 'stale' | 'fresh' | 'failed';

export type LastRun = {
	run_id: string;
	status: string;
	error: string | null;
};

export type LayersManifest = {
	project_id: string;
	scenario_id: string | null;
	/** config_hash of the config that built the live data; also the map cache key. */
	version: string | null;
	has_data: boolean;
	/** True while an apply is in flight for this project: the worker owns the
	 *  project DB exclusively, so the API can't read layers (geojson/tiles 409).
	 *  The Explore view shows a "building…" state and polls until it clears. */
	pipeline_running: boolean;
	/** Freshness verdict — the Explore state machine renders off this. */
	data_state: DataState;
	/** The in-flight run while building; otherwise the most recent run. */
	last_run: LastRun | null;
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

/** Terminal run statuses — once reached, polling stops. */
export const RUN_TERMINAL = new Set(['succeeded', 'partial_success', 'failed', 'cancelled']);

/** Humanize a task node_ref into a short step name. Loader steps are
 *  "{provider}.{role}.{keys}" → show the role (e.g. "network", "sample points");
 *  indicators are a bare slug → show it. */
function runStepLabel(nodeRef: string): string {
	const role = nodeRef.includes('.') ? nodeRef.split('.')[1] : nodeRef;
	return (role ?? nodeRef).replace(/_/g, ' ');
}

/** Poll one run until terminal, naming the active step from its task list. Drives
 *  the Explore "building…" progress. `enabled` only while `runId()` is set; stops
 *  polling once the run is terminal. Returns the run plus a `currentStep` string. */
export function runProgressQuery(runId: () => string | null) {
	return createQuery(() => ({
		queryKey: ['run', runId()],
		enabled: browser && !!runId(),
		refetchInterval: (query) => {
			const status = (query.state.data as { status?: string } | undefined)?.status;
			return status && RUN_TERMINAL.has(status) ? false : 1500;
		},
		queryFn: async () => {
			const id = runId() as string;
			const { data, error } = await api.GET('/api/v1/runs/{run_id}', {
				params: { path: { run_id: id } }
			});
			if (error || !data) throw new Error(problemMessage(error));
			// While running, peek at the task list to name the current step.
			let currentStep: string | null = null;
			if (!RUN_TERMINAL.has(data.status)) {
				const tasks = await api.GET('/api/v1/runs/{run_id}/tasks', {
					params: { path: { run_id: id } }
				});
				const items = (tasks.data?.items ?? []) as Array<{
					node_ref: string;
					status: string;
				}>;
				const active = items.find((t) => t.status === 'running');
				if (active) currentStep = runStepLabel(active.node_ref);
			}
			return { ...data, currentStep };
		}
	}));
}
