// Shared basemap for every map surface (Explore map, MapPreview).
//
// OpenFreeMap hosted vector tiles (https://openfreemap.org): no API key, no
// usage limits, no registration. `positron` is a neutral light-gray style, so
// the data layers' colours (ColorBrewer choropleth, layer accents) stay
// legible; `liberty`/`bright` are one-line swaps. MapLibre accepts the style
// URL string anywhere a StyleSpecification is accepted. Attribution ships
// inside the hosted style's source definitions.
export const BASEMAP_STYLE_URL = 'https://tiles.openfreemap.org/styles/positron';
