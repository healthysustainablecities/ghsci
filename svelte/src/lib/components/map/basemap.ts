// Shared basemap for every map surface (Explore map, Results map, MapPreview).
//
// OpenFreeMap hosted vector tiles (https://openfreemap.org): no API key, no
// usage limits, no registration. The app shell is hardcoded dark (app.html →
// `<html class="dark">`), so we use OpenFreeMap's neutral `dark` style — the
// data layers' colours (ColorBrewer choropleth, layer accents) sit on a dark
// canvas that matches the UI. `positron`/`liberty`/`bright`/`fiord` are all
// one-line swaps. MapLibre accepts the style URL string anywhere a
// StyleSpecification is accepted. Attribution ships inside the hosted style's
// source definitions.
export type BasemapStyleId = 'dark' | 'positron' | 'bright' | 'liberty' | 'fiord';

export type BasemapStyleOption = {
	id: BasemapStyleId;
	label: string;
	url: string;
};

export const OPENFREEMAP_STYLES: BasemapStyleOption[] = [
	{ id: 'dark', label: 'Dark', url: 'https://tiles.openfreemap.org/styles/dark' },
	{ id: 'positron', label: 'Positron', url: 'https://tiles.openfreemap.org/styles/positron' },
	{ id: 'bright', label: 'Bright', url: 'https://tiles.openfreemap.org/styles/bright' },
	{ id: 'liberty', label: 'Liberty', url: 'https://tiles.openfreemap.org/styles/liberty' },
	{ id: 'fiord', label: 'Fiord', url: 'https://tiles.openfreemap.org/styles/fiord' }
];

export const DEFAULT_BASEMAP_STYLE = OPENFREEMAP_STYLES[0];

export const BASEMAP_CONFIG = {
	styleUrl: DEFAULT_BASEMAP_STYLE.url,
	initialCenter: [0, 20] as [number, number],
	initialZoom: 1
} as const;

export const BASEMAP_STYLE_URL = BASEMAP_CONFIG.styleUrl;
