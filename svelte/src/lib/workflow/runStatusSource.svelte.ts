// The page that owns the run (Analysis, with its controller) registers its
// source here; the top-bar chip reads it, and falls back to the read-only
// global source on every other page. Raw: a source is a bag of getters, and a
// deep proxy would read them once and freeze them.
import type { RunStatusSource } from './runStatus';

class RunStatusSlot {
	current = $state.raw<RunStatusSource | null>(null);
}

export const runStatusSource = new RunStatusSlot();
