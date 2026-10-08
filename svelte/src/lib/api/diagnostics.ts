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

export type Incident = components['schemas']['IncidentResponse'];
export type FailedStep = components['schemas']['FailedStep'];
export type RunDiagnostics = components['schemas']['RunDiagnosticsResponse'];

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

/** What the UI should offer for a failure. Exactly one primary action. */
export type FailureAction = 'rebuild' | 'operator' | 'settings' | 'retry';

export type FailurePresentation = {
	title: string;
	/** One sentence a non-technical user can act on. */
	message: string;
	action: FailureAction;
	showRetry: boolean;
	showRebuild: boolean;
	/** The settings section that fixes it, when it is not General. */
	settings?: { section: string; label: string };
};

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
 *
 * Note on `unknown_error`: the taxonomy has no code for "a data source could
 * not be fetched", so an ordinary transient loader failure (an OSM download
 * timing out, say) classifies as `unknown_error` today. That is the single most
 * common real failure and Retry is the correct action for it, so an
 * incident-backed unknown code keeps its Retry. Adding a loader-source code
 * would let this render the more useful "Could not fetch a data source" title
 * instead of the generic one.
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

	// Legacy GHSCI 4.16's method folds the whole street network in memory, and a
	// region over its node limit is refused: the same run fails the same way, so
	// no Retry. The method follows the grid, so another grid is the way out.
	if (step.error_subtype === 'legacy_fold_too_large') {
		return {
			title: "This area is too large for legacy GHSCI 4.16's method",
			message:
				"Legacy GHSCI 4.16's method cannot yet build the street network of an area this large. Under Aggregation, choose a grid other than legacy GHSCI's: it uses the GHSCI method, which handles large areas. Then run the analysis again.",
			action: 'settings',
			showRetry: false,
			showRebuild: false,
			settings: { section: 'aggregation', label: 'Choose another grid' }
		};
	}

	if (step.error_subtype === 'no_schedulable_indicators') {
		return {
			title: 'No indicator can be computed',
			message:
				'No indicator is set to be computed, or the ones that are need data this project does not have (public transport, for instance). Under Indicators, choose at least one indicator to compute, then run the analysis again.',
			action: 'settings',
			showRetry: false,
			showRebuild: false,
			settings: { section: 'indicators', label: 'Edit indicators' }
		};
	}

	if (step.error_subtype === 'directed_network_profile') {
		return {
			title: 'Indicators need a walking street network',
			message:
				'Cycling and driving networks keep one-way streets, which the indicator routing cannot follow yet, so they can be prepared but not used for indicators. Under Street network, set the travel mode to GHSCI pedestrian or Walking, then run the analysis again.',
			action: 'settings',
			showRetry: false,
			showRebuild: false,
			settings: { section: 'network', label: 'Edit street network' }
		};
	}

	if (step.error_subtype === 'metric_crs_invalid') {
		return {
			title: 'The map projection does not fit this study area',
			message:
				"The map projection set under Region cannot measure this study area in metres: it is in degrees or feet, or made for another part of the world. Choose a projection made for your area, or leave it empty to use your area's UTM zone, then run the analysis again.",
			action: 'settings',
			showRetry: false,
			showRebuild: false,
			settings: { section: 'region', label: 'Edit map projection' }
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
			title: 'Build failed',
			message,
			action: 'operator',
			showRetry: false,
			showRebuild: false
		};
	}

	return {
		title: 'Build failed',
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
		from_run_root: true
	};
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
