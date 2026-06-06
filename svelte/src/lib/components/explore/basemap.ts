import type { StyleSpecification } from 'maplibre-gl';

// Key-free OSM raster basemap, shared by the Explore map. Mirrors the style in
// MapPreview.svelte (kept separate so the two surfaces evolve independently).
export const OSM_STYLE: StyleSpecification = {
	version: 8,
	sources: {
		osm: {
			type: 'raster',
			tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
			tileSize: 256,
			attribution: '© OpenStreetMap contributors'
		}
	},
	layers: [{ id: 'osm', type: 'raster', source: 'osm' }]
};
