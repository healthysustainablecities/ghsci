// One-shot onboarding flags, kept in localStorage and written on every change. Setup
// PROGRESS is never stored here: it is derived from the project's real state
// (onboarding/manifest.ts), so it cannot drift, and it cannot be dismissed.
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
	private flags = $state<Flags>({ ...DEFAULTS, ...readJson<Partial<Flags>>(KEY, {}) });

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
