// Shared basemap for every map, all of them BaseMap: the results map and the
// study-area map.
//
// OpenFreeMap hosted vector tiles (https://openfreemap.org): no API key, no
// usage limits, no registration. The default follows the app theme — `dark` for
// the dark shell, `positron` (the neutral pale style) for light — so the data
// layers' colours always sit on a canvas that matches the UI; the rest are
// user-selectable from the map's style menu. MapLibre accepts the style URL
// string anywhere a StyleSpecification is accepted. Attribution ships inside the
// hosted style's source definitions.
import * as m from '#lib/paraglide/messages.js';

type BasemapStyleId = 'dark' | 'positron' | 'bright' | 'liberty' | 'fiord';

/** Where every basemap request goes: style JSON, sprites, glyphs and tiles. */
export const BASEMAP_ORIGIN = 'https://tiles.openfreemap.org';

type BasemapStyleOption = {
	id: BasemapStyleId;
	label: string;
	url: string;
};

// Positron, Liberty and Fiord are names, not words.
export const OPENFREEMAP_STYLES: BasemapStyleOption[] = [
	{
		id: 'dark',
		get label() {
			return m.theme_dark();
		},
		url: `${BASEMAP_ORIGIN}/styles/dark`
	},
	{ id: 'positron', label: 'Positron', url: `${BASEMAP_ORIGIN}/styles/positron` },
	{
		id: 'bright',
		get label() {
			return m.map_basemap_bright();
		},
		url: `${BASEMAP_ORIGIN}/styles/bright`
	},
	{ id: 'liberty', label: 'Liberty', url: `${BASEMAP_ORIGIN}/styles/liberty` },
	{ id: 'fiord', label: 'Fiord', url: `${BASEMAP_ORIGIN}/styles/fiord` }
];

/** The basemap a map opens with for a given app theme. Callers pass the resolved
 *  theme rather than reading the store, so this module stays free of Svelte
 *  runtime and its unit tests can run in the node project. */
export function defaultBasemapStyleFor(theme: 'light' | 'dark'): BasemapStyleOption {
	// Explicit lookup, not `.find()`: the return type must not widen to
	// `BasemapStyleOption | undefined` for every caller.
	return theme === 'dark' ? OPENFREEMAP_STYLES[0] : OPENFREEMAP_STYLES[1];
}

export const BASEMAP_CONFIG = {
	initialCenter: [0, 20] as [number, number],
	initialZoom: 1
} as const;
