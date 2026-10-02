import type { RegionInput } from '#lib/api/queries.js';
import { regionPreviewable } from '#lib/region/previewable.js';

/** A registered canonical lattice, as the grid catalog serves it. The endpoint
 *  has no generated response model, so this is the documented boundary type. */
export type GridLattice = { name: string; cell_size_m: number; crs: string };

export type AggregationLike = {
	method?: string;
	grid_size_m?: number | null;
	active_grid_name?: string | null;
} | null;

/** The region×grain pair the cell-count estimate is asked for, or `null` when no
 *  claim can be made.
 *
 *  Lifted out of the aggregation editor so the Region tab quotes the SAME ceiling
 *  the Aggregation tab does. Two surfaces computing "how many cells is this" from
 *  different inputs is how they end up disagreeing — one warning shown, the other
 *  silent, for one project.
 *
 *  Not a pure `(config)` rule: `metric_regular` reads the draft grain (which the
 *  aggregation editor debounces, since it is a live text field there), while
 *  `canonical` needs the selected lattice resolved from the grid catalog. Both
 *  arrive as arguments rather than being fetched here, so this stays testable
 *  and has no opinion about where its inputs come from.
 *
 *  `raster_pixels` deliberately returns `null`: it is the streaming legacy-parity
 *  path with its own memory profile, and the cell estimator makes no claim for it. */
export function gridEstimateInput(
	region: RegionInput | null | undefined,
	aggregation: AggregationLike,
	gridSizeM: number | null,
	selectedGrid: GridLattice | null
): { region: RegionInput; gridSizeM: number } | null {
	if (!regionPreviewable(region)) return null;
	const method = aggregation?.method;
	if (method === 'metric_regular') {
		return gridSizeM != null && gridSizeM > 0 ? { region: region as RegionInput, gridSizeM } : null;
	}
	if (method === 'canonical' && selectedGrid != null) {
		return { region: region as RegionInput, gridSizeM: selectedGrid.cell_size_m };
	}
	return null;
}
