// Which rail panels a workspace offers, kept apart from the panel components so
// the rail's lazy wrapper can ask without importing them. The registry
// (panels.ts) reads its predicates from here.
import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';

export const panelAvailability = {
	// For the whole of a run that computes them, data preparation included.
	indicators: (workspace: AnalysisWorkspace) =>
		workspace.indicatorProgress !== null ||
		workspace.pendingPhases.includes('indicator_computation') ||
		workspace.metrics.length > 0,
	areas: (workspace: AnalysisWorkspace) => workspace.areaRows.length > 0,
	layers: (workspace: AnalysisWorkspace) => workspace.layers.length > 0,
	download: (workspace: AnalysisWorkspace) =>
		workspace.metrics.length > 0 ||
		workspace.layers.length > 0 ||
		workspace.reports.items.length > 0
};

export function hasAvailablePanel(workspace: AnalysisWorkspace): boolean {
	return Object.values(panelAvailability).some((available) => available(workspace));
}
