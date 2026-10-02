// Which rail panels a workspace offers, kept apart from the panel components so
// the rail's lazy wrapper can ask without importing them. The registry
// (panels.ts) reads its predicates from here.
import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';

export const panelAvailability = {
	'city-summary': (workspace: AnalysisWorkspace) => workspace.hasCityIndicators,
	layers: (workspace: AnalysisWorkspace) => workspace.layers.length > 0
};

export function hasAvailablePanel(workspace: AnalysisWorkspace): boolean {
	return Object.values(panelAvailability).some((available) => available(workspace));
}
