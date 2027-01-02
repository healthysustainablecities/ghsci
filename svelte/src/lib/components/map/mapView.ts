// How a map is looked at: flat from above, tilted, or tilted with the basemap's
// buildings standing up. One module every BaseMap uses, so every map in the app
// offers the same three views and behaves the same way.
import type { Map as MlMap } from 'maplibre-gl';
import * as m from '#lib/paraglide/messages.js';
import { readJson, writeJson } from '#lib/stores/_localStore.js';
import { MAP_DEFAULTS } from './mapDefaults';

export type MapView = 'flat' | 'tilted' | 'buildings';

// Labels are read at render, so a language switch shows at once.
export const MAP_VIEWS: { value: MapView; label: string }[] = [
	{
		value: 'flat',
		get label() {
			return m.map_view_flat();
		}
	},
	{
		value: 'tilted',
		get label() {
			return m.map_view_tilted();
		}
	},
	{
		value: 'buildings',
		get label() {
			return m.map_view_buildings();
		}
	}
];

const VIEW_KEY = 'ghsci_map_view';

/** The view the reader last chose on this device, else `MAP_DEFAULTS`'s. */
export function savedMapView(): MapView {
	const saved = readJson<unknown>(VIEW_KEY, null);
	return MAP_VIEWS.find((option) => option.value === saved)?.value ?? MAP_DEFAULTS.view;
}
export const saveMapView = (view: MapView): void => writeJson(VIEW_KEY, view);

const BUILDINGS = 'map-view-buildings';

/** Move the camera to the view. The building layer is `syncBuildings`'s job. */
export function applyMapView(map: MlMap, view: MapView): void {
	map.easeTo({ ...viewCamera(view), duration: 900 });
}

export const viewCamera = (view: MapView) => ({
	pitch: view === 'flat' ? 0 : view === 'tilted' ? 50 : 60,
	bearing: view === 'flat' ? 0 : -17
});

/** The buildings, if they are up, over every layer added since. Nothing moves when
 *  they are on top already, so this can answer every change of the style. */
export function raiseBuildings(map: MlMap): void {
	if (map.getLayer(BUILDINGS) && map.getLayersOrder().at(-1) !== BUILDINGS)
		map.moveLayer(BUILDINGS);
}

/** The building layer follows the view; a new basemap style drops it, so this
 *  runs again on every `style.load`. Extruded from the basemap's own vector
 *  buildings, on top of everything, so they stand over the data drawn below. */
export function syncBuildings(map: MlMap, on: boolean): void {
	if (!map.isStyleLoaded()) return;
	const has = !!map.getLayer(BUILDINGS);
	if (!on) {
		if (has) map.removeLayer(BUILDINGS);
		return;
	}
	if (has) return;
	const source = Object.entries(map.getStyle().sources).find(
		([, src]) => src.type === 'vector'
	)?.[0];
	if (!source) return;
	map.addLayer({
		id: BUILDINGS,
		type: 'fill-extrusion',
		source,
		'source-layer': 'building',
		minzoom: 12,
		paint: {
			'fill-extrusion-color': '#e7e5e4',
			'fill-extrusion-height': ['coalesce', ['get', 'render_height'], 8],
			'fill-extrusion-base': ['coalesce', ['get', 'render_min_height'], 0],
			'fill-extrusion-opacity': 0.9
		}
	});
}
