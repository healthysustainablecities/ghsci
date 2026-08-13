// App-level onboarding flags (Pattern A — same shape as preferences.svelte.ts):
// SSR-guarded constructor read, synchronous persist() on every mutation, no
// effects. These are one-shot UI flags only; the getting-started CHECKLIST
// PROGRESS is never stored here — it is derived from real project state every
// render (see onboarding/signals.ts) so it can't drift.
//
// `checklistDismissed` is gone with the standalone checklist. The remaining setup
// steps ARE the dashboard's state while setup is incomplete, and a message that
// is the state of the surface must not be dismissible (see InlineMessage) —
// dismissing the only path to a first result was a dead end.
import { readJson, writeJson } from './_localStore';

const KEY = 'ghsci_onboarding';

type Flags = {
	welcomeSeen: boolean;
	analysisTourSeen: boolean;
};

const DEFAULTS: Flags = {
	welcomeSeen: false,
	analysisTourSeen: false
};

export class OnboardingStore {
	flags = $state<Flags>({ ...DEFAULTS });

	constructor() {
		this.flags = { ...DEFAULTS, ...readJson<Partial<Flags>>(KEY, {}) };
	}

	/** First-run welcome dialog has been seen/dismissed. */
	get welcomeSeen(): boolean {
		return this.flags.welcomeSeen;
	}
	set welcomeSeen(v: boolean) {
		this.flags.welcomeSeen = v;
		this.persist();
	}

	/** The Analysis page tour has been opened at least once. Set when the tour is
	 *  torn down, by Done or by Esc alike — opening it is what "seen" means, and
	 *  a tour you abandoned halfway is not one you need offered as new. Only the
	 *  Help menu's label reads this; the tour stays replayable either way. */
	get analysisTourSeen(): boolean {
		return this.flags.analysisTourSeen;
	}
	set analysisTourSeen(v: boolean) {
		this.flags.analysisTourSeen = v;
		this.persist();
	}

	/** Re-open the onboarding surfaces (Help menu → "Getting started"). */
	replay(): void {
		this.flags.welcomeSeen = false;
		this.persist();
	}

	reset(): void {
		this.flags = { ...DEFAULTS };
		this.persist();
	}

	private persist(): void {
		writeJson(KEY, this.flags);
	}
}

export const onboardingStore = new OnboardingStore();
