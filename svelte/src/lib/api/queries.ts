// Reusable TanStack Query factories over the typed API client. The query cache
// dedups + caches reads in-session: re-entering a view or toggling back to a
// region already previewed is a cache hit, not another request. Cross-reload
// persistence is handled server-side (the file cache), so this layer is
// in-memory by design.
//
// Adding a cached read = one factory here. Queries are gated to `browser` so
// nothing fetches during SSR.
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { unwrap } from '$lib/api/submit';
import type { ProjectDraftConfig } from '$lib/stores/project.svelte';

// The region as the editor assembles it / the store holds it — a single shape
// across the editor, the store, and the preview query (type-only import, so no
// runtime cycle). Every field but `kind` is optional, so an in-progress region
// still fits.
export type RegionInput = ProjectDraftConfig['region'];

/** The actual region-preview fetch. Extracted so it can be unit-tested for
 *  dedup independently of component rendering. */
export async function fetchRegionPreview(
	region: RegionInput,
	options: { deriveCountryCode?: boolean } = {}
) {
	return unwrap(
		await api.POST('/api/v1/regions/preview', {
			body: {
				region,
				include_geometry: true,
				derive_country_code: options.deriveCountryCode ?? false
			} as never
		})
	);
}

/** Geocode a place query to its exact OSM boundary identity.
 *
 *  Returns the resolved geometry/bbox/area AND the `osm_type` + `osm_id` that
 *  PIN the boundary — apply requires these for a `kind="place"` region so the
 *  study area is reproducible (a bare name can drift as OSM/ranking changes).
 *  The region editor calls this on Update and stores the pin in the config. */
export async function resolvePlace(place: {
	query: string;
	country_code?: string | null;
	which_result?: number | null;
}) {
	return unwrap(
		await api.POST('/api/v1/regions/place/resolve', {
			body: { ...place, include_geometry: true } as never
		})
	);
}

/** Region preview keyed by the region input. `staleTime: Infinity` because the
 *  result is deterministic for a given input — the same region never needs a
 *  refetch within a session. */
export function regionPreviewQuery(region: () => RegionInput | null) {
	return createQuery(() => ({
		queryKey: queryKeys.regionPreview(region()),
		enabled: browser && region() != null,
		staleTime: Infinity,
		queryFn: () => fetchRegionPreview(region() as RegionInput)
	}));
}

/** Imperative fetch of all projects — shared by projectsQuery and callers that need
 *  the list on demand (e.g. queryClient.ensureQueryData before opening the example). */
export async function fetchProjects() {
	return unwrap(await api.GET('/api/v1/projects'));
}

/** All projects — powers the selector. Short stale time; invalidated on create. */
export function projectsQuery() {
	return createQuery(() => ({
		queryKey: queryKeys.projects(),
		enabled: browser,
		queryFn: fetchProjects
	}));
}

/** Catalog enums (countries, CRS, …) — rarely change, so cache them long. */
export function catalogEnumsQuery() {
	return createQuery(() => ({
		queryKey: queryKeys.catalogEnums(),
		enabled: browser,
		staleTime: 60 * 60_000,
		queryFn: async () => unwrap(await api.GET('/api/v1/catalog/enums'))
	}));
}

/** Upload profiles (accepted types + size caps per kind) — the single source of
 *  truth `FileUploadField` configures itself from. Changes only on release. */
export function uploadProfilesQuery() {
	return createQuery(() => ({
		queryKey: queryKeys.uploadProfiles(),
		enabled: browser,
		staleTime: 60 * 60_000,
		queryFn: async () => unwrap(await api.GET('/api/v1/uploads/profiles'))
	}));
}

/** The generated ProjectConfig JSON Schema — the YAML editor's validation
 *  contract (and the future schema-driven forms'). Changes only on release. */
export function configSchemaQuery() {
	return createQuery(() => ({
		queryKey: queryKeys.configSchema(),
		enabled: browser,
		staleTime: 60 * 60_000,
		queryFn: async () => unwrap(await api.GET('/api/v1/config/schema')) as Record<string, unknown>
	}));
}
