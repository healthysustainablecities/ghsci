/**
 * Below a pyramid layer's `native_min_zoom` the tiles carry aggregate blocks
 * that deliberately reuse ONE member's real feature id (the feature-state
 * value join must keep resolving). Painting stays correct; per-feature
 * INTERACTION does not: hovering a block would present one member's identity
 * and value as if it were the whole block. So interaction is gated, not the
 * paint. The legend's overview note (`overviewNote.ts`) tells the user why.
 */
export function isAggregateAtZoom(
	nativeMinZoom: number | null | undefined,
	mapZoom: number | null | undefined
): boolean {
	if (nativeMinZoom == null || mapZoom == null) return false;
	return mapZoom < nativeMinZoom;
}
