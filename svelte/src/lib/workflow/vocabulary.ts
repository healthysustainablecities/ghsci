// The one place any workflow enum meets a user.
//
// Three tables had grown over TWO axes that were being crushed into one:
//
//   run status  — what an execution did:  not_started · pending · blocked · ready ·
//                 running · cancelling · succeeded · failed · cancelled · skipped
//   freshness   — whether an OUTPUT is usable: unavailable · missing · current ·
//                 stale · blocked, plus the component-level running · failed ·
//                 incomplete carried by AnalysisComponentState
//
// Because both were labelled from one table, `current` had to be laundered into
// the run-status space to get a word at all — that was `settledPhaseStatus`, a
// third table whose only job was translation, and it is gone. Each caller now
// labels the axis it actually holds. The axes deliberately keep different words
// where they mean different things: a task that `succeeded` is "Completed" (an
// event finished), while an output that is `current` is "Up to date" (a property
// that can later stop being true).
import type { components } from '#lib/api/schema.js';
import { languageName } from '#lib/utils.js';
import * as m from '#lib/paraglide/messages.js';

export type Condition = 'none' | 'ok' | 'busy' | 'attention' | 'error';

/** Phase keys as users hear them. The noun and the gerund derive from ONE record
 *  so they cannot drift — three spellings of "compute indicators" is how the
 *  vocabularies multiplied in the first place. */
export const PHASES = {
	data_preparation: { name: 'Prepare data', short: 'Data', active: 'Preparing data' },
	indicator_computation: {
		name: 'Compute indicators',
		short: 'Indicators',
		active: 'Computing indicators'
	},
	report_generation: { name: 'Generate report', short: 'Report', active: 'Generating report' }
} as const;

export function phaseName(phaseKey: string | null | undefined): string {
	return PHASES[phaseKey as keyof typeof PHASES]?.name ?? '';
}

/** The one-word name a phone's run bar has room for. */
export function phaseShortName(phaseKey: string | null | undefined): string {
	return PHASES[phaseKey as keyof typeof PHASES]?.short ?? phaseName(phaseKey);
}

/** What a phase is doing right now. '' when nothing maps — callers that need a
 *  fallback use `|| '…'` (NOT `??`: '' is not nullish, and that bug once rendered
 *  a blank detail line under "Running…"). */
export function phaseActivity(phaseKey: string | null | undefined): string {
	return PHASES[phaseKey as keyof typeof PHASES]?.active ?? '';
}

/** Data-preparation steps, named by the thing each one gets or makes: the panel's
 *  stage title ("Get data", "Build") says what is done to it. Keyed by the loader's
 *  integration role — the middle segment of a `provider.role.step|step` node_ref;
 *  provider and steps are addressing. */
const STEPS: Record<string, string> = {
	region: 'Boundary',
	custom_areas: 'Custom areas',
	ndvi_year: 'Sentinel-2 images, year',
	heat_season: 'MODIS temperature, hot season',
	landsat_hot_season: 'Landsat images, hot season',
	s2_hot_season: 'Sentinel-2 images, hot season',
	osm: 'Map features',
	raster_grid: 'Population grid',
	network: 'Street network',
	sample_points: 'Sample points',
	poi: 'Destinations',
	gtfs: 'Transit stops',
	open_space: 'Open spaces',
	greenness: 'Greenness per grid cell',
	urban_heat: 'Heat data per grid cell'
};

/** The datasets with a download step of their own, by the role that reads them. */
const SOURCES: Record<string, string> = {
	osm: 'OpenStreetMap',
	raster_grid: 'Population',
	gtfs: 'Transit timetable'
};

/** The loaders whose step is in the panel's "Get data" stage beside the downloads:
 *  each brings in something from outside the app (the boundary and the custom areas
 *  the project names, the satellite images read from their provider). */
export const FETCHED_ROLES: readonly string[] = [
	'region',
	'custom_areas',
	'ndvi_year',
	'heat_season',
	'landsat_hot_season',
	's2_hot_season'
];

/** The order the panel lists steps in, within each stage: the same from run to
 *  run, so a row is always in the same place. A run may work in another order. */
export const LOADER_ORDER = [
	'region',
	'custom_areas',
	'osm',
	'raster_grid',
	'network',
	'sample_points',
	'poi',
	'gtfs',
	'open_space',
	'ndvi_year',
	'greenness',
	'heat_season',
	'landsat_hot_season',
	's2_hot_season',
	'urban_heat'
];

export function loaderRole(nodeRef: string): string {
	return nodeRef.split('.')[1] ?? nodeRef;
}

/** Whether a `loader_step` node_ref is a source download rather than the loader. */
export function isDownloadStep(nodeRef: string): boolean {
	return nodeRef.split('.')[2] === 'download';
}

/** The dataset a source download fetches. */
export function sourceName(role: string): string {
	return SOURCES[role] ?? sentenceCase(role);
}

/** What a `loader_step` task is called in the workflow panel. Unknown roles — a
 *  loader added after this table, or the `custom` role provisioning uses — fall
 *  back to the role itself, unpicked from snake_case: worse than a curated name,
 *  still a readable one, and it never leaks the provider or the step chain.
 *  A report task (`report.<template>.<language>`, one per report language) is
 *  named by its language: the template alone would print the same row N times. */
export function loaderStepName(nodeRef: string): string {
	const [provider, , language] = nodeRef.split('.');
	if (provider === 'report' && language) return languageName(language);
	const role = loaderRole(nodeRef);
	if (isDownloadStep(nodeRef)) return sourceName(role);
	return STEPS[role] ?? sentenceCase(role);
}

/** `raster_grid` → `Raster grid`. Sentence case, not the CSS `capitalize` the
 *  inspector used: that title-cases every word AND cannot restore a lost
 *  capital, which is how "OpenStreetMap" would come back as "Openstreetmap". */
export function sentenceCase(value: string): string {
	const words = value.replaceAll('_', ' ').replaceAll('-', ' ').trim();
	return words ? words[0].toUpperCase() + words.slice(1) : value;
}

const RUN_LABELS: Record<string, string> = {
	not_started: 'Not started',
	pending: 'Queued',
	blocked: 'Waiting',
	ready: 'Queued',
	running: 'Running',
	cancelling: 'Cancelling',
	succeeded: 'Completed',
	// "Stopped", not "Failed" — the toast and the failure banner on Analysis have
	// always said stopped, while the table beside them said failed.
	failed: 'Stopped',
	cancelled: 'Cancelled',
	skipped: 'Skipped'
};

const FRESHNESS_LABELS: Record<string, string> = {
	unavailable: 'Unavailable',
	missing: 'Not run',
	current: 'Up to date',
	stale: 'Out of date',
	// Partially produced is not usable, and the user's question is the same one.
	incomplete: 'Out of date',
	blocked: 'Waiting',
	running: 'Running',
	failed: 'Stopped'
};

/** The imperative for the app's ONE run command, keyed by the same freshness axis
 *  `freshnessLabel` reads (`AnalysisState.overall_status`).
 *
 *  Every surface that OFFERS the run says this. Surfaces that merely navigate to
 *  it deliberately do not — see routes/projects/[project_id]/+page.svelte, where
 *  five of seven branches point at Analysis without commanding anything.
 *
 *  No `running` entry, on purpose: while a workflow runs there is no run to
 *  start (the bar shows Cancel), so a fallback here could only name a command
 *  that is not being offered. */
const RUN_COMMANDS: Record<string, string> = {
	failed: 'Run again',
	stale: 'Update analysis',
	// Partially produced is a repair, not a first run — and it is the same repair
	// `stale` asks for, exactly as `freshnessLabel` says the same thing about both.
	incomplete: 'Update analysis',
	// Never "Re-run analysis": `current` means the CONFIGURATION has not changed,
	// and this command forces a full re-run through every descendant. The old
	// wording promised a no-op the reconciler refuses to honour.
	current: 'Re-run workflow'
};

/** A run's or task's own status. */
export function runLabel(status: string | null | undefined): string {
	if (!status) return '';
	return RUN_LABELS[status] ?? status;
}

/** What the button that starts the workflow should say. See `RUN_COMMANDS`. */
export function runCommandLabel(overallStatus: string | null | undefined): string {
	return RUN_COMMANDS[overallStatus ?? ''] ?? 'Run analysis';
}

/** Whether an output is usable — `PhaseSummary.freshness` and every
 *  `AnalysisComponentState.status`, including `overall_status`. */
export function freshnessLabel(status: string | null | undefined): string {
	if (!status) return '';
	return FRESHNESS_LABELS[status] ?? status;
}

const CONDITIONS: Record<string, Condition> = {
	current: 'ok',
	succeeded: 'ok',
	running: 'busy',
	ready: 'busy',
	cancelling: 'busy',
	failed: 'error',
	stale: 'attention',
	incomplete: 'attention',
	blocked: 'attention',
	cancelled: 'attention',
	missing: 'none',
	not_started: 'none',
	pending: 'none',
	skipped: 'none',
	unavailable: 'none'
};

/** The semantic colour bucket for any member of either axis. The one replacement
 *  for the three hand-rolled status-dot implementations. */
export function statusCondition(status: string | null | undefined): Condition {
	if (!status) return 'none';
	return CONDITIONS[status] ?? 'none';
}

/** A project's state as one condition and label, from its `overall_status`: the
 *  Overview's status line and the home page's cards say the same. A draft that is
 *  not yet a complete configuration (`incomplete`) is "Not set up", not "Out of
 *  date": it has never had results to be out of date. */
export function projectStatus(overallStatus: string | null | undefined): {
	condition: Condition;
	label: string;
} {
	if (overallStatus === 'incomplete') return { condition: 'none', label: 'Not set up' };
	return {
		condition: statusCondition(overallStatus),
		label: freshnessLabel(overallStatus) || 'Not run'
	};
}

export type ReasonCode = components['schemas']['AnalysisComponentState']['reason_codes'][number];

/** Why an output stopped being up to date. The API has always sent these; nothing
 *  rendered them, so "Out of date" was a verdict with no cause attached. */
export const REASONS: Record<ReasonCode, string> = {
	missing_map_layers: 'The input layers have not been built yet',
	missing_indicator_results: 'No indicator results have been computed yet',
	missing_report: 'The report has not been made yet',
	settings_changed: 'A project setting changed',
	region_changed: 'The study area changed',
	population_source_changed: 'The population data was updated',
	indicator_settings_changed: 'The indicator settings changed',
	upstream_output_changed: 'An earlier step produced new output',
	previous_run_failed: 'The previous run stopped before finishing',
	code_changed: 'The app was updated since this was built'
};

export function reasonText(code: string): string {
	return REASONS[code as ReasonCode] ?? code;
}

type AffectedNode = components['schemas']['AffectedNode'];

/** A data-preparation step by what it makes: the map layer's own name, so this
 *  line and the layer list agree; the three that draw no layer by their subject. */
const LOADER_NOUNS: Record<string, () => string> = {
	region: m.map_layer_region,
	network: m.map_layer_network,
	open_space: m.map_layer_open_space,
	ndvi_year: m.layer_ndvi_year,
	greenness: m.settings_section_green_space,
	custom_areas: m.settings_section_custom_areas,
	heat_season: m.layer_heat_season,
	landsat_hot_season: m.layer_landsat_hot_season,
	s2_hot_season: m.layer_s2_hot_season,
	urban_heat: m.urban_heat_label,
	poi: m.map_layer_poi,
	raster_grid: m.map_layer_population,
	gtfs: m.map_layer_pt_stop,
	sample_points: m.map_layer_sample_point
};

/** A raster layer by what it holds: the picture, as the map's layer list names it
 *  (the workflow panel names the images it is made from, `STEPS`). */
export function layerName(role: string): string {
	return LOADER_NOUNS[role]?.() ?? sentenceCase(role);
}

/** What a run would do, in one line: what it updates, then what it only checks
 *  (each of those keeps its result unless what it reads came out different).
 *  Indicators are counted, not named: a line cannot hold them. '' when nothing is named. */
export function affectedLine(nodes: ReadonlyArray<AffectedNode>): string {
	const names = (status: AffectedNode['status']) => {
		const own = nodes.filter((node) => node.status === status);
		const indicators = own.filter((node) => node.kind === 'indicator').length;
		return [
			...own
				.filter((node) => node.kind === 'loader')
				.map((node) => {
					const role = node.node.replace(/^loader:/, '');
					return LOADER_NOUNS[role]?.() ?? sourceName(role);
				}),
			...(indicators ? [m.run_affected_indicators({ count: indicators })] : []),
			...(own.some((node) => node.kind === 'report') ? [m.run_affected_report()] : [])
		].join(', ');
	};
	const updates = names('will_update');
	const checks = names('will_check');
	return [
		updates && m.run_affected_updates({ items: updates }),
		checks && m.run_affected_checks({ items: checks })
	]
		.filter(Boolean)
		.join(' · ');
}
