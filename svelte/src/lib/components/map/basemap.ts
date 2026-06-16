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
export const BASEMAP_STYLE_URL = 'https://tiles.openfreemap.org/styles/dark';
