// The open project's run, and whether its panel is open. `RunHost` (one for each open
// project) puts the run here; the top bar, the run panel and the pages read it. Raw: a run
// is a bag of getters, and a deep proxy would read them once and freeze them.
import type { ProjectRun } from './projectRun.svelte';

/** The control that opens the panel, to which focus returns. */
export const RUN_DETAILS = 'run-details';

/** Where the panel has room beside the page. */
export const BESIDE = '(min-width: 80rem)';

class CurrentRun {
	current = $state.raw<ProjectRun | null>(null);
	panelOpen = $state(false);
	/** Counts the requests to open: each one shows the latest run, open already or not. */
	asked = $state(0);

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
		this.asked++;
	};

	close = (): void => {
		this.panelOpen = false;
		document.getElementById(RUN_DETAILS)?.focus();
	};

	/** Following a link out of the panel: it goes too, unless it stands beside the page. */
	leave = (): void => {
		if (!window.matchMedia(BESIDE).matches) this.close();
	};
}

export const currentRun = new CurrentRun();
