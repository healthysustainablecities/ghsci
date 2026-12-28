// The app-wide "is analysis running?" signal, fed by the ONE workflow poll
// the root layout mounts. Readers (query refetch gates, the top-bar badge)
// consume these getters instead of each mounting their own poller.
import { isWorkflowTerminal, type WorkflowState } from '#lib/api/workflow.js';
import { fromSummary, runProgress, type RunProgress } from '#lib/workflow/progress.js';

class WorkflowActivity {
	state = $state.raw<WorkflowState | null>(null);

	get running(): boolean {
		return !!this.state && !isWorkflowTerminal(this.state.status);
	}

	/** Run-wide progress, the one figure every surface showing the run reads;
	 *  null at rest. */
	get progress(): RunProgress | null {
		if (!this.running) return null;
		return runProgress((this.state?.phases ?? []).map(fromSummary));
	}

	clear(): void {
		this.state = null;
	}
}

export const workflowActivity = new WorkflowActivity();
