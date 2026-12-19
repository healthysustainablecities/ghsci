// The DOM contract between the Analysis page and its guided tour.
//
// Separate from `analysisTour.ts` on purpose: components import THIS, and this
// pulls in nothing. Putting the names next to the driver.js import would drag
// ~8 KB of tour code into every chunk that carries an anchor, which is exactly
// what the lazy import in `analysisTour.ts` exists to avoid.
//
// Deliberately NOT `data-testid`: a test rename must not be able to break the
// tour, and vice versa. A step whose anchor was deleted is what shipped before
// (the run control once moved and took `analysis-run` with it, silently
// reducing a 3-step tour to 2), so the names live in one place and the
// e2e walkthrough asserts each one still resolves.

export const TOUR_ANCHORS = {
	/** The run-status chip: the app top bar's, or on a phone's Analysis page (where
	 *  the top bar hides it) the map pill's dot. Present in EVERY page state. */
	run: 'analysis-run',
	/** The map column, NOT the workspace wrapper that also contains the side panel. */
	map: 'analysis-map',
	/** The side panel: the indicator list, and the Downloads drill-in at its foot. */
	rail: 'analysis-rail',
	/** The indicator list inside the side panel. */
	indicator: 'analysis-indicator',
	/** The layers control in the map's control group. */
	layers: 'analysis-layers'
} as const;

/** Set alongside the map anchor: does this project have computed, readable
 *  results? The tour branches its whole story on this.
 *
 *  It is declared by the page rather than inferred from some child element,
 *  because the obvious child — the legend — appears only once values have
 *  finished PAINTING. Keying on that meant a tour opened while the first values
 *  were still in flight told someone with a fully analysed project how to run
 *  their first analysis. The page knows the answer immediately; asking it is
 *  both simpler and true earlier. */
export const TOUR_RESULTS_ATTR = 'data-tour-results';

export type TourAnchor = (typeof TOUR_ANCHORS)[keyof typeof TOUR_ANCHORS];

/** The selector form used in every step. One helper so no step hand-writes one. */
export function anchor(name: TourAnchor): string {
	return `[data-tour="${name}"]`;
}
