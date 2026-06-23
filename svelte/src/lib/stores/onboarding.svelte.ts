// App-level onboarding flags (Pattern A — same shape as preferences.svelte.ts):
// SSR-guarded constructor read, synchronous persist() on every mutation, no
// effects. These are one-shot UI flags only; the getting-started CHECKLIST
// PROGRESS is never stored here — it is derived from real project state every
// render (see onboarding/signals.ts) so it can't drift.
import { readJson, writeJson } from './_localStore';

const KEY = 'ghsci_onboarding';

type Flags = {
	welcomeSeen: boolean;
	checklistDismissed: boolean;
};

const DEFAULTS: Flags = {
	welcomeSeen: false,
	checklistDismissed: false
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

	/** The dashboard getting-started checklist has been collapsed by the user. */
	get checklistDismissed(): boolean {
		return this.flags.checklistDismissed;
	}
	set checklistDismissed(v: boolean) {
		this.flags.checklistDismissed = v;
		this.persist();
	}

	/** Re-open the onboarding surfaces (Help menu → "Getting started"). */
	replay(): void {
		this.flags.welcomeSeen = false;
		this.flags.checklistDismissed = false;
		this.persist();
	}

	private persist(): void {
		writeJson(KEY, this.flags);
	}
}

export const onboardingStore = new OnboardingStore();
