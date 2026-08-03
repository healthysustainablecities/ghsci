// Words and semantics live in $lib/workflow/vocabulary, paint in
// $lib/components/ui/status-pill; this module owns only the view types and the
// one rule for WHICH axis a phase row is showing.
import {
	type Condition,
	freshnessLabel,
	runLabel,
	statusCondition
} from '$lib/workflow/vocabulary';

export type WorkflowPhaseAction = {
	label: string;
	disabled?: boolean;
	title?: string;
};

export type WorkflowBarAction = {
	label: string;
	kind: 'run' | 'cancel';
	disabled?: boolean;
};

export type WorkflowPhaseView = {
	key: string;
	label: string;
	status: string;
	freshness?: string;
	tasksTotal?: number;
	tasksSucceeded?: number;
	warningCount?: number;
	error?: string | null;
	tasks?: ReadonlyArray<WorkflowTaskView>;
	action?: WorkflowPhaseAction | null;
};

export type WorkflowTaskView = {
	key: string;
	label: string;
	status: string;
	kind?: string;
	attempt?: number;
	required?: boolean;
	error?: string | null;
};

/** A phase row carries two independent facts — what its last execution did, and
 *  whether its output is usable. Which one the user needs depends on the row:
 *  while it is executing, the run; once it has settled, the output — EXCEPT when
 *  the run ended badly, where "Stopped" outranks any verdict about the artefact.
 *
 *  This is a selection, not a translation. The predecessor (`settledPhaseStatus`
 *  on the analysis page) rewrote freshness INTO run-status words so a single
 *  label table could serve both, which is how `current` came to mean "Complete"
 *  here and "Ready" on the dashboard. */
export function phaseState(phase: { status: string; freshness?: string }): {
	label: string;
	condition: Condition;
} {
	// ONE decision: which axis this row is showing. The label table must follow it.
	// It used to pick `status` when there was no freshness but still label from the
	// FRESHNESS table, so a run-status word with no freshness beside it fell through
	// to the raw enum — "Prepare data not_started" on a project whose analysis state
	// had not loaded yet.
	const useRunStatus =
		EXECUTING.has(phase.status) || ABANDONED.has(phase.status) || !phase.freshness;
	const source = useRunStatus ? phase.status : phase.freshness;
	return {
		label: useRunStatus ? runLabel(source) : freshnessLabel(source),
		condition: statusCondition(source)
	};
}

const EXECUTING = new Set(['ready', 'running', 'cancelling']);
const ABANDONED = new Set(['failed', 'cancelled']);
