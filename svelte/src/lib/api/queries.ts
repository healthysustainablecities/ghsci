// Reusable TanStack Query factories over the typed API client. The query cache
// dedups + caches reads in-session: re-entering a view or toggling back to a
// region already previewed is a cache hit, not another request. Cross-reload
// persistence is handled server-side (the file cache), so this layer is
// in-memory by design.
//
// Adding a cached read = one factory here. Queries are gated to `browser` so
// nothing fetches during SSR.
import { browser } from '$app/environment';
import { createQuery, queryOptions } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { unwrap } from '$lib/api/submit';
import type { components } from '$lib/api/schema';
import type { ProjectDraftConfig } from '$lib/stores/project.svelte';

// The region as the editor assembles it / the store holds it — a single shape
// across the editor, the store, and the preview query (type-only import, so no
// runtime cycle). Every field but `kind` is optional, so an in-progress region
// still fits.
export type RegionInput = ProjectDraftConfig['region'];

// Project discovery is the application's entry gate and talks to a local API.
// It must fail visibly when that API is unavailable: without a deadline, a dev
// proxy whose upstream died during startup can leave the home page pending
// forever. Eight seconds is generous for this tiny local read while keeping the
// recovery path responsive. Callers may also cancel it (TanStack does on
// unmount); AbortSignal.any preserves both cancellation reasons.
const PROJECT_LIST_TIMEOUT_MS = 8_000;

/** The backend's own default acquisition buffer (`roi/_geometry.py`'s
 *  `LEGACY_STUDY_BUFFER_M`). Named here because the generated request type marks
 *  the field required, so every caller has to send a number rather than let the
 *  server pick one. */
const LEGACY_STUDY_BUFFER_M = 1600;

function projectListSignal(callerSignal?: AbortSignal): AbortSignal {
	const deadline = AbortSignal.timeout(PROJECT_LIST_TIMEOUT_MS);
	return callerSignal ? AbortSignal.any([callerSignal, deadline]) : deadline;
}

/** The actual region-preview fetch. Extracted so it can be unit-tested for
 *  dedup independently of component rendering. */
export async function fetchRegionPreview(
	region: RegionInput,
	options: { deriveCountryCode?: boolean } = {}
) {
	return unwrap(
		await api.POST('/api/v1/regions/preview', {
			body: {
				// The draft region is deliberately looser than the preview
				// contract (partial fields mid-edit); callers gate on
				// `regionPreviewable` and the server validates for real. One
				// documented boundary cast to the GENERATED type — not `never`.
				region: region as components['schemas']['RegionPreviewRequest']['region'],
				include_geometry: true,
				derive_country_code: options.deriveCountryCode ?? false
			}
		})
	);
}

/** Region×grain cell estimate for the Aggregation editor's ceiling check.
 *  Same endpoint as the preview, but geometry-free (tiny response) and keyed
 *  by cell size too — see `queryKeys.regionGridEstimate`. */
export async function fetchRegionGridEstimate(region: RegionInput, gridSizeM: number) {
	return unwrap(
		await api.POST('/api/v1/regions/preview', {
			body: {
				// Same documented boundary cast as fetchRegionPreview above.
				region: region as components['schemas']['RegionPreviewRequest']['region'],
				include_geometry: false,
				derive_country_code: false,
				grid_size_m: gridSizeM
			}
		})
	);
}

export function regionGridEstimateQuery(
	input: () => { region: RegionInput; gridSizeM: number } | null
) {
	return createQuery(() => ({
		queryKey: queryKeys.regionGridEstimate(input()?.region ?? null, input()?.gridSizeM ?? null),
		enabled: browser && input() != null,
		staleTime: Infinity,
		queryFn: () => {
			const { region, gridSizeM } = input() as { region: RegionInput; gridSizeM: number };
			return fetchRegionGridEstimate(region, gridSizeM);
		}
	}));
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
	buffer_m?: number | null;
}) {
	return unwrap(
		await api.POST('/api/v1/regions/place/resolve', {
			body: {
				...place,
				include_geometry: true,
				// Sent explicitly, and last so it wins over the spread: the generated
				// request type marks server-defaulted fields REQUIRED, and a project
				// saved with its own buffer must not have this response computed at
				// the 1600 m default — the two would describe different footprints.
				buffer_m: place.buffer_m ?? LEGACY_STUDY_BUFFER_M
			}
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
export async function fetchProjects(signal?: AbortSignal) {
	return unwrap(
		await api.GET('/api/v1/projects', {
			signal: projectListSignal(signal)
		})
	);
}

/** All projects — powers the selector. Short stale time; invalidated on create. */
export function projectsQueryOptions() {
	return queryOptions({
		queryKey: queryKeys.projects(),
		retry: false,
		queryFn: ({ signal }) => fetchProjects(signal)
	});
}

export function projectsQuery() {
	return createQuery(() => ({
		...projectsQueryOptions(),
		enabled: browser
	}));
}

/** The project-template catalog — PUBLIC, so it loads for a logged-out visitor.
 *
 *  Computed from packaged code rather than read from a database, which is why a
 *  new template appears on the next load with no seeding step and why nothing
 *  in this list can be a project row. */
export function templatesQueryOptions() {
	return queryOptions({
		queryKey: queryKeys.templates(),
		// Changes only on release, and the server sets its own cache headers.
		staleTime: 60 * 60_000,
		queryFn: async () => unwrap(await api.GET('/api/v1/templates'))
	});
}

export function templatesQuery() {
	return createQuery(() => ({
		...templatesQueryOptions(),
		enabled: browser
	}));
}

/** Instantiate a template into a private project the caller owns.
 *
 *  `version` + `config_hash` are echoed back from what the user was shown, so a
 *  template that changed while they were reading is a 409 rather than a silent
 *  substitution of settings and estimates they never saw. Starts NO workflow. */
export async function instantiateTemplate(input: {
	templateId: string;
	projectName: string;
	templateVersion: string;
	templateHash: string;
	idempotencyKey: string;
}) {
	return unwrap(
		await api.POST('/api/v1/templates/{template_id}/instantiate', {
			params: {
				path: { template_id: input.templateId },
				// The API's one idempotency convention: the key rides the
				// Idempotency-Key header, never a body field.
				header: { 'Idempotency-Key': input.idempotencyKey }
			},
			body: {
				project_name: input.projectName,
				template_version: input.templateVersion,
				template_hash: input.templateHash
			}
		})
	);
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

/** The registered canonical lattices (the aggregation resolution ladder) —
 *  the registry is the single source of truth, so the Aggregation editor's
 *  resolution selector renders from this rather than hardcoding grains.
 *  Changes only on app release. */
export function catalogGridsQuery() {
	return createQuery(() => ({
		queryKey: queryKeys.catalogGrids(),
		enabled: browser,
		staleTime: 60 * 60_000,
		queryFn: async () => unwrap(await api.GET('/api/v1/catalog/grids'))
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
