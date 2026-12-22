// The palettes a reader can put on every map of the Analysis page instead of the shared
// scales (`#lib/colours`), which stay the default ("By topic"). Perceptual palettes
// (Viridis…Cividis) are sampled from d3's continuous interpolators at N evenly-spaced
// stops, high to low; ColorBrewer sequential palettes use d3's pre-quantised N-class
// `scheme*` arrays (defined for 3..9 classes).
//
// Darker means more in every one, as on the shared scales, so the classes keep their
// order for a colour-blind reader and in greyscale. Turbo, a rainbow, was dropped: its
// lightness rises and then falls, and it leans on red against green, so those readers
// could not tell which of two classes is the higher. A saved Turbo pick paints by topic.
//
// The colours feed the ONE ChoroplethScale (#lib/choropleth) that drives the map and
// its legend. The CLASS COUNT is a separate, frontend-owned classification preference
// (see `#lib/choropleth/classification.js`).
import * as m from '#lib/paraglide/messages.js';
import {
	interpolateViridis,
	interpolateMagma,
	interpolateInferno,
	interpolatePlasma,
	interpolateCividis,
	schemeBlues,
	schemeGreens,
	schemeYlOrRd,
	schemeYlGnBu
} from 'd3-scale-chromatic';
import { MAX_CLASSES, MIN_CLASSES } from '#lib/choropleth/index.js';
import { scaleColours, type ScaleName } from '#lib/colours/index.js';
import type { MapPrefs } from './paint.js';

interface Palette {
	id: string;
	label: string;
	/** Its `n` class colours, lowest first. */
	colours: (n: number) => readonly string[];
}

/** `n` colours of a d3 interpolator, which runs dark to light, from its light end. */
const sampled = (interpolator: (t: number) => string) => (n: number) =>
	Array.from({ length: n }, (_, i) => interpolator(n > 1 ? 1 - i / (n - 1) : 0));

const scheme = (byCount: readonly (readonly string[])[]) => (n: number) =>
	byCount[Math.max(MIN_CLASSES, Math.min(MAX_CLASSES, n))];

/** The curated set offered in the picker. The colormaps' own names stay as they are; a
 *  descriptive name is a message, read through a getter once the app's language is
 *  known. */
export const PALETTES: readonly Palette[] = [
	{ id: 'viridis', label: 'Viridis', colours: sampled(interpolateViridis) },
	{ id: 'magma', label: 'Magma', colours: sampled(interpolateMagma) },
	{ id: 'inferno', label: 'Inferno', colours: sampled(interpolateInferno) },
	{ id: 'plasma', label: 'Plasma', colours: sampled(interpolatePlasma) },
	{ id: 'cividis', label: 'Cividis', colours: sampled(interpolateCividis) },
	{
		id: 'blues',
		get label() {
			return m.palette_blues();
		},
		colours: scheme(schemeBlues)
	},
	{
		id: 'greens',
		get label() {
			return m.palette_greens();
		},
		colours: scheme(schemeGreens)
	},
	{
		id: 'ylorrd',
		get label() {
			return m.palette_ylorrd();
		},
		colours: scheme(schemeYlOrRd)
	},
	{
		id: 'ylgnbu',
		get label() {
			return m.palette_ylgnbu();
		},
		colours: scheme(schemeYlGnBu)
	}
];

/** The `n` class colours of a map on the Analysis page, lowest first: the reader's
 *  palette, else `scale`, the shared one of what the map shows. */
export const mapRamp = (prefs: MapPrefs, scale: ScaleName, n: number): readonly string[] =>
	PALETTES.find(({ id }) => id === prefs.mapColours)?.colours(n) ?? scaleColours(scale, n);
