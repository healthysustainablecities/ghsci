// Reusable TanStack Query factories over the typed API client. The query cache
// dedups + caches reads in-session: re-entering a view or toggling back to a
// region already previewed is a cache hit, not another request. Cross-reload
// persistence is handled server-side (the file cache), so this layer is
// in-memory by design.
//
// Adding a cached read = one factory here. Queries are gated to `browser` so
// nothing fetches during SSR.
import { browser } from '$app/env';
import { createQuery, keepPreviousData, queryOptions } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { pollInterval } from '#lib/api/queryClient.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { statusOf, unwrap } from '#lib/api/submit.js';
import {
	fetchCandidates,
	fetchCheck,
	fetchDays,
	fetchDownload,
	type GtfsDownload
} from '#lib/api/gtfs.js';
import type { components } from '#lib/api/schema.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';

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

function projectListSignal(callerSignal?: AbortSignal): AbortSignal {
	const deadline = AbortSignal.timeout(PROJECT_LIST_TIMEOUT_MS);
	return callerSignal ? AbortSignal.any([callerSignal, deadline]) : deadline;
}

/** The actual region-preview fetch. */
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
async function fetchRegionGridEstimate(region: RegionInput, gridSizeM: number) {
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

/** Ranked areal candidates for a free-text place query — the picker's read.
 *
 *  Distinct from `resolvePlace` on purpose: this runs per keystroke and must not
 *  resolve full geometry behind the geocoder's 1 req/s lock. `signal` is
 *  forwarded so a superseded search is dropped rather than awaited. */
async function fetchPlaceCandidates(
	search: { query: string; country_code?: string | null; limit?: number },
	signal?: AbortSignal
) {
	return unwrap(
		await api.POST('/api/v1/regions/place/search', {
			body: {
				query: search.query,
				country_code: search.country_code ?? null,
				// Sent explicitly because the generated request type marks defaulted
				// fields required; 10 is the server's own default and the geocoder's
				// configured `max_results`.
				limit: search.limit ?? 10
			},
			signal
		})
	);
}

/** The debounced candidate list behind the region search field.
 *
 *  `placeholderData: keepPreviousData` because the debounced string is part of
 *  the key: without it every keystroke swaps in a fresh cache entry and the list
 *  blanks between renders, which reads as "no matches" rather than "searching". */
export function placeSearchQuery(
	input: () => { query: string; countryCode: string | null } | null
) {
	return createQuery(() => ({
		queryKey: queryKeys.placeSearch(input()?.query ?? '', input()?.countryCode ?? null),
		// A service outside the app: asked again by the person, not by the page.
		refetchInterval: false as const,
		enabled: browser && input() != null,
		staleTime: Infinity,
		placeholderData: keepPreviousData,
		queryFn: ({ signal }) => {
			const current = input() as { query: string; countryCode: string | null };
			return fetchPlaceCandidates(
				{ query: current.query, country_code: current.countryCode },
				signal
			);
		}
	}));
}

/** Resolve a place to its exact OSM boundary identity.
 *
 *  Returns the resolved geometry/bbox/area AND the `osm_type` + `osm_id` that
 *  PIN the boundary — apply requires these for a `kind="place"` region so the
 *  study area is reproducible (a bare name can drift as OSM/ranking changes).
 *
 *  Forwards the pin when the caller already has one: pinned requests take the
 *  geocoder's `/lookup` path, which returns that exact boundary, instead of
 *  re-running a ranked search that can hand back a DIFFERENT place. `buffer_m`
 *  goes with it so the response describes the same footprint a preview of the
 *  saved region would — the page reuses it as one. */
export async function resolvePlace(place: {
	query: string;
	country_code?: string | null;
	which_result?: number | null;
	osm_type?: 'node' | 'way' | 'relation' | null;
	osm_id?: number | null;
	/** Required, not defaulted: the generated request type marks it so (the same
	 *  shape as `include_geometry`), and a caller that forgets it would silently
	 *  get a 1600 m footprint back for a region that has none. */
	buffer_m: number;
}) {
	return unwrap(
		await api.POST('/api/v1/regions/place/resolve', {
			body: { ...place, include_geometry: true }
		})
	);
}

/** Region preview keyed by the region input. `staleTime: Infinity` because the
 *  result is deterministic for a given input — the same region never needs a
 *  refetch within a session. */
export function regionPreviewOptions(region: RegionInput | null) {
	return queryOptions({
		queryKey: queryKeys.regionPreview(region),
		staleTime: Infinity,
		queryFn: () => fetchRegionPreview(region as RegionInput)
	});
}

export function regionPreviewQuery(region: () => RegionInput | null) {
	return createQuery(() => ({
		...regionPreviewOptions(region()),
		// A service outside the app: asked again by the person, not by the page.
		refetchInterval: false as const,
		enabled: browser && region() != null
	}));
}

/** What the custom-areas preview reads: the draft region the areas are clipped
 *  to, the CRSs the run would read and measure them in, and the project's
 *  `custom_areas` config (the server reads the file and its options from it). */
export type CustomAreasPreviewInput = {
	region: RegionInput;
	defaultSourceCrs: string | null;
	metricCrs: string | null;
	areas: components['schemas']['CustomAreasConfig'];
};

async function fetchCustomAreasPreview(input: CustomAreasPreviewInput) {
	const crs = (id: string | null) => (id ? { id } : null);
	return unwrap(
		await api.POST('/api/v1/custom-areas/preview', {
			body: {
				// The same documented boundary cast as fetchRegionPreview.
				region: input.region as components['schemas']['CustomAreasPreviewRequest']['region'],
				default_source_crs: crs(input.defaultSourceCrs),
				metric_crs: crs(input.metricCrs),
				areas: input.areas
			}
		})
	);
}

/** The custom areas as the run would read them, clipped to the draft region:
 *  for the Aggregation page's map and summary. Deterministic for its input, as
 *  the region preview is. */
export function customAreasPreviewQuery(input: () => CustomAreasPreviewInput | null) {
	return createQuery(() => ({
		queryKey: queryKeys.customAreasPreview(input()),
		// A service outside the app: asked again by the person, not by the page.
		refetchInterval: false as const,
		enabled: browser && input() != null,
		staleTime: Infinity,
		queryFn: () => fetchCustomAreasPreview(input() as CustomAreasPreviewInput)
	}));
}

/** Imperative fetch of all projects — shared by projectsQuery and callers that need
 *  the list on demand (e.g. queryClient.ensureQueryData before opening the example). */
async function fetchProjects(signal?: AbortSignal) {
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

/** The caller's projects as the home page shows them: each with its status, last
 *  run, country, year and study-area outline, most recent activity first. Always
 *  refetched on mount (a run may have ended since), and every 10 s while one of
 *  them is running; TanStack pauses that while the tab is hidden. */
export function projectCardsQuery() {
	return createQuery(() => ({
		queryKey: queryKeys.projectCards(),
		enabled: browser,
		retry: false,
		staleTime: 0,
		refetchInterval: pollInterval<{ status: string }[]>((cards) =>
			cards?.some((card) => card.status === 'running') ? 10_000 : false
		),
		queryFn: async ({ signal }: { signal: AbortSignal }) =>
			unwrap(await api.GET('/api/v1/projects/cards', { signal: projectListSignal(signal) }))
	}));
}

/** The project-template catalog — PUBLIC, so it loads for a logged-out visitor.
 *
 *  Computed from packaged code rather than read from a database, which is why a
 *  new template appears on the next load with no seeding step and why nothing
 *  in this list can be a project row. */
function templatesQueryOptions() {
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

/** The app languages this deployment offers, base language first — fixed per
 *  release and deployment, so cache them long. */
export function catalogLanguagesQuery() {
	return createQuery(() => ({
		queryKey: queryKeys.catalogLanguages(),
		enabled: browser,
		staleTime: 60 * 60_000,
		queryFn: async () => unwrap(await api.GET('/api/v1/catalog/languages'))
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
export function configSchemaOptions() {
	return queryOptions({
		queryKey: queryKeys.configSchema(),
		staleTime: 60 * 60_000,
		queryFn: async () => unwrap(await api.GET('/api/v1/config/schema')) as Record<string, unknown>
	});
}

export function configSchemaQuery() {
	return createQuery(() => ({ ...configSchemaOptions(), enabled: browser }));
}

/** The catalogue's timetables for the project's study area, ranked; no feed is
 *  downloaded. Keeps the previous list while a search is typed. */
export function gtfsCandidatesQuery(
	input: () => { projectId: string; region: unknown; q: string; enabled: boolean }
) {
	return createQuery(() => ({
		queryKey: queryKeys.gtfsCandidates(input().projectId, input().region, input().q),
		// A service outside the app: asked again by the person, not by the page.
		refetchInterval: false as const,
		enabled: browser && !!input().projectId && input().enabled,
		staleTime: 5 * 60_000,
		placeholderData: keepPreviousData,
		retry: false,
		queryFn: ({ signal }) => fetchCandidates(input().projectId, input().q, signal)
	}));
}

/** One timetable's facts for the study area (range reads, four at a time), as
 *  options for `createQueries`: the list checks its rows together. A busy server
 *  (503) is asked again; anything else is the row's own failure. */
export function gtfsCheckOptions(
	projectId: string,
	region: unknown,
	feedId: string,
	enabled: boolean
) {
	return queryOptions({
		queryKey: queryKeys.gtfsCheck(projectId, region, feedId),
		enabled: browser && enabled,
		staleTime: 6 * 60 * 60_000,
		retry: (failures: number, error: unknown) => failures < 3 && statusOf(error) === 503,
		retryDelay: 2000,
		// A list checks dozens of feeds at their publishers: three tries, then the row says so.
		refetchInterval: false as const,
		queryFn: ({ signal }) => fetchCheck(projectId, feedId, signal)
	});
}

/** The hours and days the saved draft's timetables are measured in. */
export function gtfsDaysQuery(
	input: () => { projectId: string; draft: unknown; enabled: boolean }
) {
	return createQuery(() => ({
		queryKey: queryKeys.gtfsDays(input().projectId, input().draft),
		// A service outside the app: asked again by the person, not by the page.
		refetchInterval: false as const,
		enabled: browser && input().enabled,
		staleTime: 5 * 60_000,
		placeholderData: keepPreviousData,
		retry: (failures: number, error: unknown) => failures < 3 && statusOf(error) === 503,
		queryFn: ({ signal }) => fetchDays(input().projectId, signal)
	}));
}

/** A download started on Add, polled every 1.5 s until it is ready or failed. */
export function gtfsDownloadQuery(input: () => { projectId: string; downloadId: string | null }) {
	return createQuery(() => ({
		queryKey: queryKeys.gtfsDownload(input().projectId, input().downloadId),
		enabled: browser && input().downloadId != null,
		retry: false,
		// Polls until the download is done, or the server does not know it (a 404:
		// the card asks for it again, and refetches).
		refetchInterval: pollInterval<GtfsDownload>((download) =>
			download?.state === 'ready' || download?.state === 'failed' ? false : 1500
		),
		queryFn: ({ signal }) => fetchDownload(input().projectId, input().downloadId as string, signal)
	}));
}
