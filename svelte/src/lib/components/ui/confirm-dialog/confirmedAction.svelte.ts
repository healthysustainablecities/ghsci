/** What the dialog asks, and what happens on yes. */
export interface ConfirmableAction {
	title: string;
	description: string;
	confirmLabel: string;
	/** The phrase to type first. */
	requireText?: string;
	run: () => Promise<void>;
}

/** A page's actions that ask first, one at a time, with the outcome the page shows.
 *  Draw it with `ConfirmedActionDialog`. */
export class ConfirmedAction {
	open = $state(false);
	pending = $state.raw<ConfirmableAction | null>(null);
	busy = $state(false);
	error = $state<string | null>(null);
	notice = $state<string | null>(null);

	ask(action: ConfirmableAction): void {
		this.error = null;
		this.notice = null;
		this.pending = action;
		this.open = true;
	}

	async confirm(): Promise<void> {
		if (!this.pending) return;
		this.busy = true;
		this.error = null;
		try {
			await this.pending.run();
		} catch (error) {
			this.error = error instanceof Error ? error.message : String(error);
		} finally {
			this.busy = false;
			this.pending = null;
		}
	}
}
