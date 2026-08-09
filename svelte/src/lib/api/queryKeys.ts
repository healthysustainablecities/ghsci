// Single source of truth for TanStack Query keys. Every query factory in
// `lib/api/*` and every `invalidateQueries` / `setQueryData` / `fetchQuery` call
// site builds its key here, so renaming a key can't silently break invalidation
// in some other file. (Before this, each key was a bare string-array literal
// duplicated across ~14 factories + ~20 call sites with no type link between
// them — a rename in one place left the others stale with no compiler error.)
//
// Per-entity helpers come in two grains where call sites need both: the specific
// key (e.g. `layers(projectId)`) and the broader PREFIX that `invalidateQueries`
// matches against (e.g. `layersAll()` / `layerGeojsonForProject(projectId)`,
// since TanStack invalidation matches by key prefix).
import type { RegionInput } from '$lib/api/queries';

export const queryKeys = {
	projects: () => ['projects'] as const,
	templates: () => ['templates'] as const,
	template: (templateId: string) => ['templates', templateId] as const,
	catalogEnums: () => ['catalog', 'enums'] as const,
	catalogMetrics: () => ['catalog', 'metrics'] as const,
	uploadProfiles: () => ['upload-profiles'] as const,
	configSchema: () => ['config', 'schema'] as const,
	regionPreview: (region: RegionInput | null) => ['region-preview', region] as const,

	layers: (projectId: string) => ['layers', projectId] as const,
	layersAll: () => ['layers'] as const,
	layerGeojson: (projectId: string, typeSlug: string, generation: string | null) =>
		['layer-geojson', projectId, typeSlug, generation] as const,
	layerGeojsonForProject: (projectId: string) => ['layer-geojson', projectId] as const,

	runDiagnostics: (runId: string | null) => ['run-diagnostics', runId] as const,

	resultValues: (projectId: string, resultSetId: string | null) =>
		['result-values', projectId, resultSetId] as const,
	resultValuesForProject: (projectId: string) => ['result-values', projectId] as const,

	projectIndicators: (projectId: string) => ['project-indicators', projectId] as const,
	projectIndicatorsAll: () => ['project-indicators'] as const,

	projectAssets: (projectId: string) => ['project-assets', projectId] as const,
	analysisState: (projectId: string) => ['analysis-state', projectId] as const,

	projectWorkflowState: (projectId: string) => ['project-workflow-state', projectId] as const,
	workflowRun: (workflowRunId: string) => ['workflow-run', workflowRunId] as const
};
