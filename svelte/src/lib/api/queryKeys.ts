// Single source of truth for TanStack Query keys. Every query factory in
// `lib/api/*` and every `invalidateQueries` / `setQueryData` / `fetchQuery` call
// site builds its key here, so renaming a key can't silently break invalidation
// in some other file. (Before this, each key was a bare string-array literal
// duplicated across ~14 factories + ~20 call sites with no type link between
// them — a rename in one place left the others stale with no compiler error.)
//
// Per-entity helpers come in two grains where call sites need both: the specific
// key (e.g. `layers(projectId)`) and the broader PREFIX that `invalidateQueries`
// matches against (e.g. `layersAll()`, since TanStack invalidation matches by
// key prefix).
import type { CustomAreasPreviewInput, RegionInput } from '#lib/api/queries.js';

export const queryKeys = {
	projects: () => ['projects'] as const,
	// Under `projects` on purpose: every invalidation of the list refreshes the
	// cards too, with no second call at each site.
	projectCards: () => ['projects', 'cards'] as const,
	adminUsers: () => ['admin', 'users'] as const,
	adminSweep: () => ['admin', 'users', 'sweep'] as const,
	templates: () => ['templates'] as const,
	catalogEnums: () => ['catalog', 'enums'] as const,
	catalogGrids: () => ['catalog', 'grids'] as const,
	catalogLanguages: () => ['catalog', 'languages'] as const,
	catalogMetrics: () => ['catalog', 'metrics'] as const,
	// The server resolves the SAVED draft's `indicators.display`; carrying it in the
	// key refetches the list the moment a changed choice is saved.
	projectMetrics: (projectId: string, savedDisplay: unknown) =>
		['project-metrics', projectId, savedDisplay] as const,
	uploadProfiles: () => ['upload-profiles'] as const,
	configSchema: () => ['config', 'schema'] as const,
	regionPreview: (region: RegionInput | null) => ['region-preview', region] as const,
	// Keyed on what the preview reads of the config, so choosing Grid or Results by
	// areas does not fetch it again.
	customAreasPreview: (input: CustomAreasPreviewInput | null) =>
		[
			'custom-areas-preview',
			input && {
				...input,
				areas: {
					path: input.areas.path,
					name_column: input.areas.name_column,
					layer: input.areas.layer,
					where: input.areas.where,
					source_crs: input.areas.source_crs
				}
			}
		] as const,
	// GTFS answers depend on the project's saved draft (its study area, its
	// timetables), which the server reads; `draft` is the part they depend on.
	gtfsCandidates: (projectId: string, region: unknown, q: string) =>
		['gtfs-candidates', projectId, region, q] as const,
	gtfsCheck: (projectId: string, region: unknown, feedId: string) =>
		['gtfs-check', projectId, region, feedId] as const,
	gtfsDays: (projectId: string, draft: unknown) => ['gtfs-days', projectId, draft] as const,
	gtfsDownload: (projectId: string, downloadId: string | null) =>
		['gtfs-download', projectId, downloadId] as const,
	// Place candidates are a property of the query, not of the project, so this
	// key is deliberately project-free: two projects searching "Turin" share one
	// cached list. The page clears the field on a project switch, since
	// `keepPreviousData` would otherwise leave the old project's list on screen.
	placeSearch: (query: string, countryCode: string | null) =>
		['place-search', query, countryCode] as const,
	// Separate from regionPreview: the estimate varies by cell size, and folding
	// grid_size_m into the shared key would churn every plain-preview call site.
	regionGridEstimate: (region: RegionInput | null, gridSizeM: number | null) =>
		['region-grid-estimate', region, gridSizeM] as const,

	layers: (projectId: string) => ['layers', projectId] as const,
	layersAll: () => ['layers'] as const,
	layerGeojson: (projectId: string, typeSlug: string, generation: string | null) =>
		['layer-geojson', projectId, typeSlug, generation] as const,
	/** The study region's outline, of every generation. */
	regionLayers: (projectId: string) => ['layer-geojson', projectId, 'region'] as const,
	rasterTileJson: (url: string | null) => ['raster-tilejson', url] as const,

	runDiagnostics: (runId: string | null) => ['run-diagnostics', runId] as const,

	resultSummary: (projectId: string, resultSetId: string | null, minimum: number | null) =>
		['result-summary', projectId, resultSetId, minimum] as const,
	resultClasses: (
		projectId: string,
		resultSetId: string | null,
		breaks: readonly number[],
		minimum: number | null
	) => ['result-classes', projectId, resultSetId, [...breaks], minimum] as const,

	projectIndicators: (projectId: string) => ['project-indicators', projectId] as const,
	projectIndicatorsAll: () => ['project-indicators'] as const,
	// `version` names the published region results, so a new generation is a new
	// key and the old entry is never served for it.
	citySummary: (projectId: string, version: string) =>
		['city-summary', projectId, version] as const,
	citySummaries: (projectId: string) => ['city-summary', projectId] as const,
	accessViews: (projectId: string) => ['access-view', projectId] as const,
	accessView: (projectId: string, key: string, version: string) =>
		['access-view', projectId, key, version] as const,
	accessAnswer: (
		projectId: string,
		key: string,
		version: string,
		areas: boolean,
		mode: string,
		threshold: number | null,
		breaks: readonly number[]
	) =>
		[
			'access-view',
			projectId,
			key,
			version,
			'answer',
			areas,
			mode,
			threshold,
			[...breaks]
		] as const,
	cityCompare: (projectIds: readonly string[]) => ['city-compare', ...projectIds] as const,
	areaSummary: (projectId: string, version: string) =>
		['area-summary', projectId, version] as const,
	areaSummaries: (projectId: string) => ['area-summary', projectId] as const,

	citySnapshots: (projectId: string) => ['city-snapshots', projectId] as const,
	citySnapshot: (projectId: string, snapshotId: string) =>
		['city-snapshot', projectId, snapshotId] as const,
	cityComparison: (projectId: string, olderId: string, newerId: string) =>
		['city-comparison', projectId, olderId, newerId] as const,
	projectSources: (projectId: string) => ['project-sources', projectId] as const,
	// `generation` names the published map whose data the credits are of.
	projectAttributions: (projectId: string) => ['project-attribution', projectId] as const,
	projectAttribution: (projectId: string, generation: string) =>
		['project-attribution', projectId, generation] as const,
	analysisState: (projectId: string) => ['analysis-state', projectId] as const,
	projectWorkspace: (projectId: string) => ['project-workspace', projectId] as const,

	projectWorkflowState: (projectId: string) => ['project-workflow-state', projectId] as const,
	workflowRun: (workflowRunId: string) => ['workflow-run', workflowRunId] as const,
	runHistory: (projectId: string) => ['run-history', projectId] as const
};
