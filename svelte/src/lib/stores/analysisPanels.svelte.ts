// Analysis rail UI state (Pattern A — same shape as onboarding.svelte.ts /
// preferences.svelte.ts): SSR-guarded constructor read, synchronous persist() on
// every mutation, no effects.
//
// Two things live here: whether the rail is expanded, and which mutually
// exclusive contextual tool is active. The selected tool is keyed by the
// registry id (`lib/analysis/panels.ts`), never by index or label.
import { readJson, writeJson } from './_localStore';

const KEY = 'ghsci_analysis_panels';

type State = {
	/** Rail expanded (320px column / raised sheet) vs collapsed (icon strip / bar). */
	railOpen: boolean;
	/** The one contextual tool shown below the persistent indicator selector. */
	activePanelId: string;
};

// A persisted id that is no longer in the registry (the retired `distribution`
// tool, for one) is harmless: the rail falls back to its first available panel.
const DEFAULTS: State = {
	railOpen: true,
	activePanelId: 'city-summary'
};

export class AnalysisPanelsStore {
	state = $state<State>({ ...DEFAULTS });

	constructor() {
		const stored = readJson<Partial<State>>(KEY, {});
		this.state = {
			railOpen: stored.railOpen ?? DEFAULTS.railOpen,
			activePanelId: stored.activePanelId ?? DEFAULTS.activePanelId
		};
	}

	get railOpen(): boolean {
		return this.state.railOpen;
	}

	setRailOpen(open: boolean): void {
		this.state.railOpen = open;
		this.persist();
	}

	toggleRail(): void {
		this.setRailOpen(!this.state.railOpen);
	}

	get activePanelId(): string {
		return this.state.activePanelId;
	}

	setActivePanel(id: string): void {
		this.state.activePanelId = id;
		this.persist();
	}

	/** Expand the rail AND select one panel — what clicking an icon in the collapsed
	 *  strip means. One call so the two writes can't half-apply. */
	reveal(id: string): void {
		this.state.railOpen = true;
		this.state.activePanelId = id;
		this.persist();
	}

	reset(): void {
		this.state = { ...DEFAULTS };
		this.persist();
	}

	private persist(): void {
		writeJson(KEY, this.state);
	}
}

export const analysisPanels = new AnalysisPanelsStore();
