// What every map opens with. Change a default here and nowhere else: the base
// map, the Analysis opacity control, the layer catalogue and the Overview map all
// read this. A view or an opacity the reader chose on their device wins over it.
import type { BasemapStyleId } from './basemap';
import type { MapView } from './mapView';

export const MAP_DEFAULTS = {
	/** The view of a map that offers the choice: '2D', 'Tilted' or '3D buildings'. */
	view: 'buildings',
	/** The basemap under each app theme. */
	basemap: { light: 'positron', dark: 'dark' },
	/** How opaque a layer that paints the whole city is, 0.1 to 1. */
	surfaceOpacity: 0.75
} as const satisfies {
	view: MapView;
	basemap: Record<'light' | 'dark', BasemapStyleId>;
	surfaceOpacity: number;
};
