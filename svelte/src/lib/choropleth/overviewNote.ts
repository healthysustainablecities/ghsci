/** Which overview-blocks legend note applies, if any.
 *
 * Below a pyramid layer's `native_min_zoom` the tiles carry aggregate blocks,
 * not native cells — and the block aggregation follows the indicator's own
 * declaration: `aggregation_method === 'weighted_mean'` blocks are
 * population-weighted (see the tile export), everything else is a plain
 * member average. Two different truths, so two notes; the caller maps the
 * kind to its localized message.
 *
 * A metric that is NOT baked gets its own kind: below the switch its values
 * cannot be shown at all (see `ValueRef`'s `none`), which the reader has to be
 * told rather than left to infer from a suspiciously uniform map.
 */
export type OverviewNoteKind = 'pop_weighted' | 'averaged' | 'unbaked';

export function overviewNoteKind(args: {
	/** The painted layer's advertised pyramid switch; null/undefined = no pyramid. */
	nativeMinZoom: number | null | undefined;
	/** Live camera zoom; null until the map reports. */
	mapZoom: number | null;
	/** The painted metric rides in the tiles (blocks carry its aggregated value). */
	baked: boolean;
	/** The painted indicator's declared aggregation method. */
	aggregationMethod: string | null | undefined;
}): OverviewNoteKind | null {
	const { nativeMinZoom, mapZoom, baked, aggregationMethod } = args;
	if (nativeMinZoom == null || mapZoom == null || mapZoom >= nativeMinZoom) return null;
	// Not in the tiles: the blocks on screen carry one member cell's id, so the
	// per-cell values the client holds cannot be painted onto them without
	// asserting one cell's value for the whole block. Say so and paint nothing
	// rather than paint something untrue.
	if (!baked) return 'unbaked';
	return aggregationMethod === 'weighted_mean' ? 'pop_weighted' : 'averaged';
}
