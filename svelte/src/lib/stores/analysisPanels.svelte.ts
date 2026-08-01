// Analysis rail UI state (Pattern A — same shape as onboarding.svelte.ts /
// preferences.svelte.ts): SSR-guarded constructor read, synchronous persist() on
// every mutation, no effects.
//
// Two things live here: whether the rail is expanded, and which panels are open.
// Panel state is keyed by the REGISTRY id (`lib/analysis/panels.ts`), never by
// index or label — an id is the stable thing across a reorder or a rename, and
// this blob outlives both. An unknown id read back from storage is ignored; a
// panel with no stored entry falls back to its `defaultOpen`, so ADDING a panel
// needs no migration.
import { readJson, writeJson } from './_localStore';

const KEY = 'ghsci_analysis_panels';

type State = {
	/** Rail expanded (320px column / raised sheet) vs collapsed (icon strip / bar). */
	railOpen: boolean;
	/** Panel id → open. Absent id = use the registry's `defaultOpen`. */
	panels: Record<string, boolean>;
};

const DEFAULTS: State = {
	railOpen: true,
	panels: {}
};

export class AnalysisPanelsStore {
	state = $state<State>({ ...DEFAULTS, panels: {} });

	constructor() {
		const stored = readJson<Partial<State>>(KEY, {});
		this.state = {
			...DEFAULTS,
			...stored,
			// Defensive: a hand-edited or truncated blob could carry a non-object here,
			// and spreading that would make every `panels[id]` read throw.
			panels: { ...(stored.panels ?? {}) }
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

	/** Open state for a panel, falling back to its registry default. */
	isOpen(id: string, defaultOpen: boolean): boolean {
		return this.state.panels[id] ?? defaultOpen;
	}

	setOpen(id: string, open: boolean): void {
		this.state.panels[id] = open;
		this.persist();
	}

	/** Expand the rail AND open one panel — what clicking an icon in the collapsed
	 *  strip means. One call so the two writes can't half-apply. */
	reveal(id: string): void {
		this.state.railOpen = true;
		this.state.panels[id] = true;
		this.persist();
	}

	private persist(): void {
		writeJson(KEY, this.state);
	}
}

export const analysisPanels = new AnalysisPanelsStore();
