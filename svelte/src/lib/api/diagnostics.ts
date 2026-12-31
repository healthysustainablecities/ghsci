// Run diagnostics: what failed, why, and the ONE action a user should take. Not
// every failure may offer Retry: after a storage fatal it would repeat the write
// that broke the database.
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';
import type { SettingId } from '#lib/settings/registry.js';
import * as m from '#lib/paraglide/messages.js';
import { loaderRole, loaderStepName } from '#lib/workflow/vocabulary.js';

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
		enabled: !!runId(),
		staleTime: 60_000,
		queryFn: async (): Promise<RunDiagnostics> =>
			unwrap(
				await api.GET('/api/v1/runs/{run_id}/diagnostics', {
					params: { path: { run_id: runId()! } }
				})
			)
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
	/** The setting that fixes it; unset is the Project page's "Edit configuration". */
	settings?: { id: SettingId; label: string };
};

/** A refusal the user fixes in one setting. */
type SettingsFailure = {
	title: () => string;
	message: () => string;
	setting: SettingId;
	label: () => string;
};

const OSM_EXTRACT: SettingsFailure = {
	title: m.run_failure_osm_title,
	message: m.run_failure_osm_message,
	setting: 'streets',
	label: m.run_failure_edit_osm
};

const NO_STREETS: SettingsFailure = {
	title: m.run_failure_streets_title,
	message: m.run_failure_streets_message,
	setting: 'boundary',
	label: m.run_failure_edit_region
};

/** Keyed by `error_subtype`, the code the backend names the cause with. None of
 *  these offers Retry: the same configuration fails the same way. */
const SETTINGS_FAILURES: Record<string, SettingsFailure> = {
	metric_crs_invalid: {
		title: m.run_failure_projection_title,
		message: m.run_failure_projection_message,
		setting: 'projection',
		label: m.run_failure_edit_projection
	},
	metric_crs_not_stored: {
		title: m.run_failure_projection_storage_title,
		message: m.run_failure_projection_storage_message,
		setting: 'projection',
		label: m.run_failure_edit_projection
	},
	region_source_invalid: {
		title: m.run_failure_region_title,
		message: m.run_failure_region_message,
		setting: 'boundary',
		label: m.run_failure_edit_region
	},
	osm_network_filter_empty: NO_STREETS,
	osm_network_graph_empty: NO_STREETS,
	population_source_invalid: {
		title: m.run_failure_population_title,
		message: m.run_failure_population_message,
		setting: 'population',
		label: m.run_failure_edit_population
	},
	osm_source_invalid: OSM_EXTRACT,
	osm_source_coverage_insufficient: OSM_EXTRACT,
	osm_source_coverage_unknown: OSM_EXTRACT,
	osm_source_unsorted: OSM_EXTRACT,
	osm_pbf_unsorted: OSM_EXTRACT,
	osm_incomplete_way_references: OSM_EXTRACT,
	custom_areas_source_invalid: {
		title: m.run_failure_custom_areas_title,
		message: m.run_failure_custom_areas_message,
		setting: 'own-areas',
		label: m.run_failure_edit_custom_areas
	},
	directed_network_profile: {
		title: m.run_failure_network_title,
		message: m.run_failure_network_message,
		setting: 'travel-mode',
		label: m.run_failure_edit_network
	},
	gtfs_source_invalid: {
		title: m.run_failure_gtfs_title,
		message: m.run_failure_gtfs_message,
		setting: 'timetables',
		label: m.run_failure_edit_gtfs
	},
	gtfs_feed_unreadable: {
		title: m.run_failure_timetable_title,
		message: m.run_failure_timetable_message,
		setting: 'timetables',
		label: m.run_failure_edit_gtfs
	},
	gtfs_no_stops_in_area: {
		title: m.run_failure_no_stops_title,
		message: m.run_failure_no_stops_message,
		setting: 'timetables',
		label: m.run_failure_edit_gtfs
	},
	gtfs_service_day_invalid: {
		title: m.run_failure_service_day_title,
		message: m.run_failure_service_day_message,
		setting: 'timetable-days',
		label: m.run_failure_edit_gtfs
	},
	no_schedulable_indicators: {
		title: m.run_failure_no_indicators_title,
		message: m.run_failure_no_indicators_message,
		setting: 'population',
		label: m.run_failure_edit_sources
	},
	indicator_settings_invalid: {
		title: m.run_failure_indicators_title,
		message: m.run_failure_indicators_message,
		setting: 'indicator-parameters',
		label: m.run_failure_edit_indicators
	},
	project_identity_changed: {
		title: m.run_failure_identity_title,
		message: m.run_failure_identity_message,
		setting: 'name',
		label: m.run_failure_edit_identity
	}
};

function settingsFailure(subtype: string | null): SettingsFailure | null {
	return subtype && Object.hasOwn(SETTINGS_FAILURES, subtype) ? SETTINGS_FAILURES[subtype] : null;
}

/** Codes where only an operator can help, and a user retry is actively unwise. */
const OPERATOR_ONLY = new Set(['worker_process_crash', 'orchestration_invariant']);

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
					? m.run_failure_storage_consequence()
					: m.run_failure_storage(),
			message,
			action: 'rebuild',
			showRetry: false
		};
	}

	if (OPERATOR_ONLY.has(step.error_code)) {
		return {
			title:
				step.error_code === 'worker_process_crash'
					? m.run_failure_crash()
					: m.run_failure_internal(),
			message,
			action: 'operator',
			showRetry: true
		};
	}

	// A pinned snapshot its provider no longer serves: no setting brings it back,
	// and running again fails the same way. Only the source update check moves on.
	if (step.error_subtype === 'source_pin_unavailable') {
		return {
			title: m.source_pin_unavailable_title(),
			message: m.source_pin_unavailable_message({
				dataset: step.dataset ?? loaderStepName(step.node_ref)
			}),
			action: 'update',
			showRetry: false
		};
	}

	if (step.error_code === 'source_fetch_failed') {
		const title = m.run_download_failed({ source: loaderStepName(step.node_ref) });
		if (step.error_subtype === 'source_access_denied') {
			const refused = { title, message: m.problem_source_denied(), showRetry: true };
			// Only a timetable has a source to correct in Settings.
			return loaderRole(step.node_ref) === 'gtfs'
				? {
						...refused,
						action: 'settings',
						settings: { id: 'timetables', label: m.problem_timetable_settings() }
					}
				: { ...refused, action: 'retry' };
		}
		if (step.error_subtype === 'source_interrupted' || step.error_subtype === 'source_unavailable')
			return {
				title,
				message:
					step.error_subtype === 'source_interrupted'
						? m.problem_source_interrupted()
						: m.problem_source_unavailable(),
				action: 'retry',
				showRetry: true
			};
	}
	const fix = settingsFailure(step.error_subtype);
	if (fix) {
		return {
			title: fix.title(),
			message: fix.message(),
			action: 'settings',
			showRetry: false,
			settings: { id: fix.setting, label: fix.label() }
		};
	}

	if (step.error_code === 'unresolvable_config') {
		return {
			title: m.run_failure_config(),
			message,
			action: 'settings',
			showRetry: false
		};
	}

	if (step.error_code === 'expectation_failure') {
		return {
			title: m.run_failure_check(),
			message,
			action: 'settings',
			showRetry: true
		};
	}

	if (step.error_code === 'db_locked') {
		return {
			title: m.run_failure_busy(),
			message,
			action: 'retry',
			showRetry: true
		};
	}

	if (step.error_code === 'earth_engine_unavailable') {
		return {
			title: m.run_problem_satellite_title(),
			message,
			action: 'retry',
			showRetry: true
		};
	}

	// No incident: a pre-incidents run. The flags above are defaults, not
	// findings, so nothing here is known about the database.
	if (step.incident_id === null) {
		return {
			title: m.run_failure_stopped(),
			message,
			action: 'operator',
			showRetry: true
		};
	}

	return {
		title: m.run_failure_stopped(),
		message,
		action: 'retry',
		showRetry: true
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
 *  file are one problem. So are the satellite steps Earth Engine stopped, though each
 *  words its own error. */
export function byCause(steps: readonly FailedStep[]): FailedStep[][] {
	const causes = new Map<string, FailedStep[]>();
	for (const step of steps) {
		const cause = step.from_run_root
			? 'run'
			: step.error_code === 'earth_engine_unavailable'
				? step.error_code
				: JSON.stringify([step.error_code, step.error_subtype, step.technical_summary]);
		causes.set(cause, [...(causes.get(cause) ?? []), step]);
	}
	return [...causes.values()];
}

/** Technical-details lines for the collapsed disclosure panel + copy action. In English
 *  whatever the reader's language: they are for whoever repairs the server.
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
