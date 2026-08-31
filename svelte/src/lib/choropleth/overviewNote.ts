/** Which overview-blocks legend note applies, if any.
 *
 * Below a pyramid layer's `native_min_zoom` the tiles carry aggregate blocks,
 * not native cells — and the block aggregation differs by unit: population-
 * share scores (`score_0_100`) are population-weighted (see the tile export),
 * everything else is a plain member average. Two different truths, so two
 * notes; the caller maps the kind to its localized message.
 */
export type OverviewNoteKind = 'pop_weighted' | 'averaged';

export function overviewNoteKind(args: {
	/** The painted layer's advertised pyramid switch; null/undefined = no pyramid. */
	nativeMinZoom: number | null | undefined;
	/** Live camera zoom; null until the map reports. */
	mapZoom: number | null;
	/** The painted metric rides in the tiles (blocks carry its aggregated value). */
	baked: boolean;
	/** The painted indicator's unit token. */
	unit: string | null | undefined;
}): OverviewNoteKind | null {
	const { nativeMinZoom, mapZoom, baked, unit } = args;
	if (nativeMinZoom == null || mapZoom == null || mapZoom >= nativeMinZoom) return null;
	if (!baked) return null;
	return unit === 'score_0_100' ? 'pop_weighted' : 'averaged';
}
