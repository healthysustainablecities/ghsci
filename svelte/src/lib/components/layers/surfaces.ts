// Surfaces: the layers that paint the whole city (Population, the satellite
// composites). Of those that are on only one can be seen, so only one is drawn:
// the one switched on last. The panel says of the others what covers them.
import type { LayerManifestEntry } from '#lib/api/layers.js';

export type SurfaceLayer = Pick<LayerManifestEntry, 'type_slug' | 'surface' | 'z_index'> & {
	visible: boolean;
	/** When it was last switched on in this visit; absent for a saved choice. */
	shownAt?: number;
};

/** The mark in the draw order every raster is placed before: mounted first in the
 *  map, so it is under each line, point, cell and result. */
export const UNDER_VECTORS = 'input-layers:floor';

let clock = 0;
/** A stamp later than every earlier one, for the layer just switched on. */
export const nextShown = (): number => (clock += 1);

/** The surface that is drawn: the visible one switched on last; among saved
 *  choices, the one the registry draws highest. `null` with none visible. */
export function topSurface(layers: readonly SurfaceLayer[]): string | null {
	let top: SurfaceLayer | null = null;
	for (const layer of layers) {
		if (!layer.surface || !layer.visible) continue;
		const later =
			!top ||
			(layer.shownAt ?? 0) > (top.shownAt ?? 0) ||
			((layer.shownAt ?? 0) === (top.shownAt ?? 0) && layer.z_index > top.z_index);
		if (later) top = layer;
	}
	return top?.type_slug ?? null;
}

/** What a visible surface is hidden under, which is what the reader sees in its
 *  place: `above`, the name of a result drawn over every input layer, while there is
 *  one; else the slug of the surface drawn instead of it. `null` when it shows. */
export function coveredBy(
	layer: SurfaceLayer,
	layers: readonly SurfaceLayer[],
	above: string | null
): { slug: string } | { name: string } | null {
	if (!layer.surface || !layer.visible) return null;
	if (above) return { name: above };
	const top = topSurface(layers);
	return top !== layer.type_slug && top !== null ? { slug: top } : null;
}
