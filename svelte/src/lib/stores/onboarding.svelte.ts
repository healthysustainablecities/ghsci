// App-level onboarding flags (Pattern A — same shape as preferences.svelte.ts):
// SSR-guarded constructor read, synchronous persist() on every mutation, no
// effects. These are one-shot UI flags only; the getting-started CHECKLIST
// PROGRESS is never stored here — it is derived from real project state every
// render (see onboarding/manifest.ts) so it can't drift.
//
// `checklistDismissed` is gone with the standalone checklist. The remaining setup
// steps ARE the dashboard's state while setup is incomplete, and a message that
// is the state of the surface must not be dismissible (see InlineMessage) —
// dismissing the only path to a first result was a dead end.
import { readJson, writeJson } from './_localStore';

const KEY = 'ghsci_onboarding';

type Flags = {
	analysisTourSeen: boolean;
	exampleHidden: boolean;
};

const DEFAULTS: Flags = {
	analysisTourSeen: false,
	exampleHidden: false
};

class OnboardingStore {
	flags = $state<Flags>({ ...DEFAULTS });

	constructor() {
		this.flags = { ...DEFAULTS, ...readJson<Partial<Flags>>(KEY, {}) };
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

	/** The example row on the projects page was dismissed. The example stays in the
	 *  New project dialog, and on the page when there are no projects at all. */
	get exampleHidden(): boolean {
		return this.flags.exampleHidden;
	}
	set exampleHidden(v: boolean) {
		this.flags.exampleHidden = v;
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
