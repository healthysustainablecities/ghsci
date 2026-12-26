// The open project's run, and whether its panel is open. `RunHost` (one for each open
// project) puts the run here; the top bar, the run panel and the pages read it. Raw: a run
// is a bag of getters, and a deep proxy would read them once and freeze them.
import type { ProjectRun } from './projectRun.svelte';

/** The control that opens the panel, to which focus returns. */
export const RUN_DETAILS = 'run-details';

class CurrentRun {
	current = $state.raw<ProjectRun | null>(null);
	panelOpen = $state(false);

	/** Put `run` here; the returned function takes it away, and its panel with it. */
	enter(run: ProjectRun): () => void {
		this.current = run;
		return () => {
			if (this.current !== run) return;
			this.current = null;
			this.panelOpen = false;
		};
	}

	open = (): void => {
		this.panelOpen = true;
	};

	close = (): void => {
		this.panelOpen = false;
		document.getElementById(RUN_DETAILS)?.focus();
	};
}

export const currentRun = new CurrentRun();
