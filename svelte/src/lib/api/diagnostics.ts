// Run diagnostics: what failed, why, and the ONE action a user should take.
//
// Replaces deriving failures from `/runs/{id}/tasks`, which carries only a raw
// exception string. That string was rendered verbatim in a monospace block next
// to an unconditional Retry button — so a user whose project database had been
// invalidated by a storage fatal was shown a DuckDB stack message and invited to
// press a button that could not possibly work, and might repeat the write that
// broke it.
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';
import * as m from '#lib/paraglide/messages.js';
import { loaderStepName } from '#lib/workflow/vocabulary.js';

export type Incident = components['schemas']['IncidentResponse'];
export type FailedStep = components['schemas']['FailedStep'];
type RunDiagnostics = components['schemas']['RunDiagnosticsResponse'];

/** One run's failure detail: root cause plus per-failed-step incidents, joined
 *  server-side. Not polled — a run with diagnostics is already terminal. Stays
 *  answerable after `reset_project` deleted the run row, which is the whole
 *  point: reset is the recovery action for the failures these describe. */
export function runDiagnosticsQuery(runId: () => string | null) {
	return createQuery(() => ({
		queryKey: queryKeys.runDiagnostics(runId()),
		enabled: browser && !!runId(),
		staleTime: 60_000,
		queryFn: async (): Promise<RunDiagnostics> => {
			return unwrap(
				await api.GET('/api/v1/runs/{run_id}/diagnostics', {
					params: { path: { run_id: runId() as string } }
				})
			);
		}
	}));
}

/** What the UI should offer for a failure. Exactly one primary action.
 *  `update`: look for newer source data. */
type FailureAction = 'rebuild' | 'operator' | 'settings' | 'retry' | 'update';

export type FailurePresentation = {
	title: string;
	/** One sentence a non-technical user can act on. */
	message: string;
	action: FailureAction;
	showRetry: boolean;
	showRebuild: boolean;
	/** The settings section that fixes it; unset is General's "Edit configuration". */
	settings?: { section: string; label: string };
};

/** A refusal the user fixes in one settings section. */
type SettingsFailure = { title: string; message: string; section: string; label: string };

const OSM_EXTRACT: SettingsFailure = {
	title: 'The OpenStreetMap data cannot be used for this study area',
	message:
		'The OpenStreetMap extract does not cover the whole study area, or the file is missing, incomplete or not sorted. Under OSM Data, choose an extract that covers your study area, or let GHSCI download one, then run the analysis again.',
	section: 'osm',
	label: 'Edit OSM data'
};

const NO_STREETS: SettingsFailure = {
	title: 'No streets found in the study area',
	message:
		'OpenStreetMap has no streets for the chosen travel mode inside the study area. Check the study area under Region and the travel mode under Street network, then run the analysis again.',
	section: 'region',
	label: 'Edit study area'
};

/** Keyed by `error_subtype`, the code the backend names the cause with. None of
 *  these offers Retry: the same configuration fails the same way. */
const SETTINGS_FAILURES: Record<string, SettingsFailure> = {
	metric_crs_invalid: {
		title: 'The map projection does not fit this study area',
		message:
			"The map projection set under Region cannot measure this study area in metres: it is in degrees or feet, made for another part of the world, or stretches distances there, as Web Mercator does away from the equator. Choose a projection made for your area, or leave it empty to use your area's UTM zone, then run the analysis again.",
		section: 'region',
		label: 'Edit map projection'
	},
	region_source_invalid: {
		title: 'The study area cannot be used',
		message:
			'The study area could not be read: its file is missing, too large or in an unsupported format, or the place was chosen without its OpenStreetMap boundary. Under Region, set the study area again, then run the analysis again.',
		section: 'region',
		label: 'Edit study area'
	},
	osm_network_filter_empty: NO_STREETS,
	osm_network_graph_empty: NO_STREETS,
	population_source_invalid: {
		title: 'The population data cannot be used',
		message:
			'This project has no population data yet, or its population raster does not cover the study area or cannot be used with the chosen grid. Under Population, upload a raster that covers your study area or choose a dataset to download, then run the analysis again.',
		section: 'population',
		label: 'Edit population'
	},
	osm_source_invalid: OSM_EXTRACT,
	osm_source_coverage_insufficient: OSM_EXTRACT,
	osm_source_coverage_unknown: OSM_EXTRACT,
	osm_source_unsorted: OSM_EXTRACT,
	osm_pbf_unsorted: OSM_EXTRACT,
	osm_incomplete_way_references: OSM_EXTRACT,
	// Messages, read when shown: the entries above predate the catalogue.
	custom_areas_source_invalid: {
		get title() {
			return m.run_failure_custom_areas_title();
		},
		get message() {
			return m.run_failure_custom_areas_message();
		},
		section: 'aggregation',
		get label() {
			return m.run_failure_edit_custom_areas();
		}
	},
	directed_network_profile: {
		title: 'Indicators need a walking street network',
		message:
			'Cycling and driving networks keep one-way streets, which the indicator routing cannot follow yet, so they can be prepared but not used for indicators. Under Street network, set the travel mode to GHSCI pedestrian or Walking, then run the analysis again.',
		section: 'network',
		label: 'Edit street network'
	},
	gtfs_source_invalid: {
		title: 'A public transport feed cannot be used',
		message:
			'A public transport feed is missing, too large or not a GTFS .zip file. Under Public transport, upload it again or choose a feed to download, then run the analysis again.',
		section: 'gtfs',
		label: 'Edit public transport'
	},
	gtfs_feed_unreadable: {
		title: 'A timetable cannot be read',
		message:
			'The departures of a timetable this project uses could not be worked out from its file. Under Public transport, use another copy of it or another timetable, then run the analysis again.',
		section: 'gtfs',
		label: 'Edit public transport'
	},
	gtfs_no_stops_in_area: {
		title: 'No public transport in the chosen days and hours',
		message:
			'No stop in the study area has a departure in the chosen hours on the chosen days. Under Public transport, pick other days or hours, or another timetable, then run the analysis again.',
		section: 'gtfs',
		label: 'Edit public transport'
	},
	gtfs_service_day_invalid: {
		title: 'Public transport needs one representative service date',
		message:
			'Public transport is missing its representative service date, or its feeds name different ones. Choose one representative service date under Public transport, then run the analysis again.',
		section: 'gtfs',
		label: 'Edit public transport'
	},
	no_schedulable_indicators: {
		title: 'No indicator can be computed',
		message:
			'No indicator is set to be computed, or the ones that are need data this project does not have (public transport, for instance). Under Indicators, choose at least one indicator to compute, then run the analysis again.',
		section: 'indicators',
		label: 'Edit indicators'
	},
	indicator_settings_invalid: {
		title: 'Some indicator settings cannot be used',
		message:
			'The indicator settings name indicators this project cannot compute, or give them settings they do not take. Under Indicators, review your choices, then run the analysis again.',
		section: 'indicators',
		label: 'Edit indicators'
	},
	project_identity_changed: {
		title: "This project's name no longer matches",
		message:
			"This project's name or code name changed after its data was first prepared, and both stay fixed once a project exists. Put the original name back under General, or create a new project.",
		section: 'general',
		label: 'Edit project name'
	},
	custom_data_unsupported: {
		title: 'Custom data cannot be used yet',
		message:
			"Custom data sources cannot be used in a run yet. Remove them from the project's configuration, then run the analysis again.",
		section: 'config',
		label: 'Edit configuration'
	}
};

function settingsFailure(subtype: string | null): SettingsFailure | null {
	return subtype && Object.hasOwn(SETTINGS_FAILURES, subtype) ? SETTINGS_FAILURES[subtype] : null;
}

/** The source the failure names, else the step's own name. */
function pinnedDataset(step: FailedStep): string {
	return step.dataset ?? loaderStepName(step.node_ref);
}

/** Codes where only an operator can help, and a user retry is actively unwise. */
const OPERATOR_ONLY = new Set([
	'worker_process_crash',
	'runtime_incompatible',
	'orchestration_invariant'
]);

/**
 * Map one failed step to its presentation.
 *
 * The safety rules, in order, are the two the plan states as invariants:
 *
 * 1. **Never offer Retry when the database was invalidated.** The write path
 *    that broke it is exactly what a retry would run again, and the project's
 *    storage cannot accept writes until it is rebuilt.
 * 2. **Never offer Retry after a worker process crash.** The process died
 *    before it could report, so the database's condition is *unknown* — which
 *    is different from *known bad*, and equally not safe to retry into.
 *
 * Everything below those two is a UX call, and it hangs on a distinction worth
 * naming: `database_invalidated === false` on an incident is an ASSERTION (the
 * server classified the exception and found no invalidation), whereas the same
 * value on a step with no incident at all is a DEFAULT — a run recorded before
 * incidents existed, about which nothing is known. The first earns a Retry; the
 * second does not.
 */
export function failurePresentation(step: FailedStep): FailurePresentation {
	const message = step.user_message;

	if (step.database_invalidated) {
		return {
			title:
				step.error_code === 'db_invalidated_consequence'
					? 'Step stopped with the storage failure'
					: 'Project storage stopped safely',
			message,
			action: 'rebuild',
			showRetry: false,
			showRebuild: true
		};
	}

	if (OPERATOR_ONLY.has(step.error_code)) {
		return {
			title:
				step.error_code === 'worker_process_crash'
					? 'The build stopped unexpectedly'
					: step.error_code === 'runtime_incompatible'
						? 'Server needs attention'
						: 'Internal error',
			message,
			action: 'operator',
			showRetry: false,
			showRebuild: false
		};
	}

	// A pinned snapshot its provider no longer serves: no setting brings it back,
	// and running again fails the same way. Only the source update check moves on.
	if (step.error_subtype === 'source_pin_unavailable') {
		return {
			title: m.source_pin_unavailable_title(),
			message: m.source_pin_unavailable_message({ dataset: pinnedDataset(step) }),
			action: 'update',
			showRetry: false,
			showRebuild: false
		};
	}

	const fix = settingsFailure(step.error_subtype);
	if (fix) {
		return {
			title: fix.title,
			message: fix.message,
			action: 'settings',
			showRetry: false,
			showRebuild: false,
			settings: { section: fix.section, label: fix.label }
		};
	}

	if (step.error_code === 'unresolvable_config') {
		return {
			title: 'Configuration incomplete',
			message,
			action: 'settings',
			showRetry: false,
			showRebuild: false
		};
	}

	if (step.error_code === 'expectation_failure') {
		return {
			title: 'A data check did not pass',
			message,
			action: 'settings',
			showRetry: true,
			showRebuild: false
		};
	}

	if (step.error_code === 'db_locked') {
		return {
			title: 'Busy — try again',
			message,
			action: 'retry',
			showRetry: true,
			showRebuild: false
		};
	}

	// No incident: a pre-incidents run. The flags above are defaults, not
	// findings, so nothing here is known about the database.
	if (step.incident_id === null) {
		return {
			title: 'The analysis stopped',
			message,
			action: 'operator',
			showRetry: false,
			showRebuild: false
		};
	}

	return {
		title: 'The analysis stopped',
		message,
		action: 'retry',
		showRetry: true,
		showRebuild: false
	};
}

/** A run that failed before any of its steps ran (a configuration refused at
 *  launch, a worker that failed while preparing) has a run-scoped incident and
 *  no failed step: that incident is the run's one shared cause. */
export function runScopedStep(incident: Incident): FailedStep {
	return {
		task_id: incident.id,
		node_ref: incident.component,
		incident_id: incident.id,
		error_code: incident.error_code,
		error_subtype: incident.error_subtype,
		severity: incident.severity,
		retryable: incident.retryable,
		database_invalidated: incident.database_invalidated,
		user_message: incident.user_message,
		technical_summary: incident.technical_summary,
		from_run_root: true,
		dataset:
			typeof incident.diagnostic_context?.dataset === 'string'
				? incident.diagnostic_context.dataset
				: null
	};
}

/** The failed step that decides what can be done: the most restrictive one. One
 *  invalidated database means the whole answer is a rebuild, whatever the rest say. */
export function decidingStep(steps: readonly FailedStep[]): FailedStep | null {
	return (
		steps.find((step) => step.database_invalidated) ??
		steps.find((step) => !failurePresentation(step).showRetry) ??
		steps[0] ??
		null
	);
}

/** A phase's failed steps; a failure before any step ran counts as one. */
export function failedStepsOf(diagnostics: RunDiagnostics | undefined): FailedStep[] {
	const steps = diagnostics?.failed_steps ?? [];
	const root = diagnostics?.root_incident;
	return steps.length || !root ? steps : [runScopedStep(root)];
}

/** Failed steps by what stopped them: twenty indicators that could not read one missing
 *  file are one problem. */
export function byCause(steps: readonly FailedStep[]): FailedStep[][] {
	const causes = new Map<string, FailedStep[]>();
	for (const step of steps) {
		const cause = step.from_run_root
			? 'run'
			: JSON.stringify([step.error_code, step.error_subtype, step.technical_summary]);
		causes.set(cause, [...(causes.get(cause) ?? []), step]);
	}
	return [...causes.values()];
}

/** Technical-details lines for the collapsed disclosure panel + copy action.
 *  Never a traceback — `technical_summary` is a redacted one-liner by
 *  construction, and these endpoints are unauthenticated. */
export function technicalDetails(step: FailedStep, incident: Incident | null): string[] {
	const lines = [
		`Step: ${step.node_ref}`,
		`Error code: ${step.error_code}${step.error_subtype ? ` (${step.error_subtype})` : ''}`
	];
	if (step.incident_id) lines.push(`Incident: ${step.incident_id}`);
	if (incident) {
		lines.push(`Occurred: ${incident.occurred_at}`);
		lines.push(`GHSCI: ${incident.code_version}`);
		for (const [name, version] of Object.entries(incident.runtime_versions ?? {})) {
			lines.push(`${name}: ${version}`);
		}
	}
	if (step.technical_summary) lines.push(`Detail: ${step.technical_summary}`);
	return lines;
}
