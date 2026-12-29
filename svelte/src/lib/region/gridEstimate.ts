import type { RegionInput } from '#lib/api/queries.js';
import { regionPreviewable } from '#lib/region/previewable.js';

/** A registered canonical lattice, as the grid catalog serves it. The endpoint
 *  has no generated response model, so this is the documented boundary type. */
type GridLattice = { name: string; cell_size_m: number; crs: string };

/** The lattices in the grid catalog's answer; none until it comes. */
export function gridLattices(catalog: unknown): GridLattice[] {
	return (catalog as { items?: GridLattice[] } | undefined)?.items ?? [];
}

type AggregationLike = {
	method?: string;
	grid_size_m?: number | null;
	active_grid_name?: string | null;
} | null;

/** What the cell count is asked for: the study area and the size of a cell, `null` with
 *  neither a boundary nor a grid the estimate covers. `raster_pixels` has none: it
 *  streams, with a memory use of its own. */
export function gridEstimateInput(
	region: RegionInput | null | undefined,
	aggregation: AggregationLike,
	selectedGrid: GridLattice | null
): { region: RegionInput; gridSizeM: number } | null {
	if (!regionPreviewable(region)) return null;
	const method = aggregation?.method;
	if (method === 'metric_regular') {
		const gridSizeM = aggregation?.grid_size_m;
		return gridSizeM != null && gridSizeM > 0 ? { region: region as RegionInput, gridSizeM } : null;
	}
	if (method === 'canonical' && selectedGrid != null) {
		return { region: region as RegionInput, gridSizeM: selectedGrid.cell_size_m };
	}
	return null;
}
