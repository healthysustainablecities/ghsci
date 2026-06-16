// TanStack Query factories for the Explore map: the layer manifest, the region
// bbox (for the initial fit), and per-layer GeoJSON (lazy — only fetched while a
// layer is toggled on, since the rendering component mounts/unmounts per layer).
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { problemMessage, unwrap } from '$lib/api/submit';

export type LayerTransport = 'geojson' | 'mvt' | 'raster';

/** Graduated-colour scale for a choropleth layer, computed server-side so every
 *  tile + the legend share the same class breaks. `breaks` are interior quantile
 *  boundaries (strictly increasing); the frontend maps them to ramp colours. */
export type ChoroplethMeta = {
	attribute: string;
	breaks: number[];
	min: number;
	max: number;
};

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
	/** When set, the layer is drawn as a graduated choropleth (its per-feature
	 *  value rides in the geojson `properties` / MVT tile under `attribute`);
	 *  otherwise a flat single-colour fill. */
	choropleth: ChoroplethMeta | null;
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
 *  query key). Mounted only while the layer is visible → lazy by construction.
 *  Optional `enabled` gates the fetch on a caller predicate (e.g. /results only
 *  fetches grid_cell once the manifest confirms the layer exists, avoiding a
 *  premature 404); it shares the cache key with the Explore map's fetch. */
export function layerGeojsonQuery(
	projectId: () => string,
	typeSlug: () => string,
	enabled: () => boolean = () => true
) {
	return createQuery(() => ({
		queryKey: ['layer-geojson', projectId(), typeSlug()],
		enabled: browser && !!projectId() && enabled(),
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

import { roleFromNodeRef, stepLabel } from '$lib/components/explore/pipelineSteps';

/** One pipeline step in run order, for the Explore "building…" checklist. */
export type RunStep = {
	/** Loader role / indicator slug (the checklist key). */
	key: string;
	/** Friendly display name. */
	label: string;
	/** Task lifecycle status (pending / ready / running / succeeded / …). */
	status: string;
};

/** Poll one run until terminal, exposing its task list as ordered steps. Drives
 *  the Explore "building…" progress. `enabled` only while `runId()` is set; stops
 *  polling once the run is terminal. Returns the run plus `currentStep` (the
 *  active step's label) and `steps` (the full ordered checklist). */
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
			// While running, fetch the task list for the per-step checklist + the
			// active step's name. Tasks come back in run (topological) order.
			let currentStep: string | null = null;
			let steps: RunStep[] = [];
			if (!RUN_TERMINAL.has(data.status)) {
				const tasks = await api.GET('/api/v1/runs/{run_id}/tasks', {
					params: { path: { run_id: id } }
				});
				const items = (tasks.data?.items ?? []) as Array<{
					node_ref: string;
					status: string;
				}>;
				steps = items.map((t) => {
					const key = roleFromNodeRef(t.node_ref);
					return { key, label: stepLabel(key), status: t.status };
				});
				const active = steps.find((s) => s.status === 'running');
				if (active) currentStep = active.label;
			}
			return { ...data, currentStep, steps };
		}
	}));
}

/** A failed run's failing steps — powers the Explore "Build failed" detail. Fetches
 *  the run's tasks and returns the genuinely failed ones (not cascade "skipped"),
 *  each with a friendly step name + the exception message. Enabled only when a
 *  `runId` is given (the failed run); not polled (the run is terminal). */
export function runFailuresQuery(runId: () => string | null) {
	return createQuery(() => ({
		queryKey: ['run-failures', runId()],
		enabled: browser && !!runId(),
		staleTime: 60_000,
		queryFn: async () => {
			const id = runId() as string;
			const { data, error } = await api.GET('/api/v1/runs/{run_id}/tasks', {
				params: { path: { run_id: id } }
			});
			if (error || !data) throw new Error(problemMessage(error));
			const items = (data.items ?? []) as Array<{
				node_ref: string;
				status: string;
				error: string | null;
			}>;
			return items
				.filter((t) => t.status === 'failed')
				.map((t) => ({ step: stepLabel(roleFromNodeRef(t.node_ref)), error: t.error ?? 'failed' }));
		}
	}));
}
