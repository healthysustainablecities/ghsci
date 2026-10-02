// The app-wide "is analysis running?" signal, fed by the ONE workflow poll
// the root layout mounts. Readers (query refetch gates, the top-bar badge)
// consume these getters instead of each mounting their own poller — the same
// single-writer shape the legacy SSE activeRun store had, minus the SSE and
// minus the second source of truth.
import { isWorkflowTerminal, type WorkflowPhase, type WorkflowState } from '#lib/api/workflow.js';
import { activePhase } from '#lib/workflow/phase.js';

class WorkflowActivity {
	state = $state<WorkflowState | null>(null);

	get running(): boolean {
		return !!this.state && !isWorkflowTerminal(this.state.status);
	}

	get phase(): WorkflowPhase | null {
		return this.running ? activePhase(this.state?.phases ?? []) : null;
	}

	get phaseKey(): string | null {
		return this.phase?.phase_key ?? null;
	}

	clear(): void {
		this.state = null;
	}
}

export const workflowActivity = new WorkflowActivity();
