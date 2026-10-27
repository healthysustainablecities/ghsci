// Industry-standard choropleth palettes the user can pick in Preferences → Map
// appearance. Perceptual palettes (Viridis…Cividis) are sampled from d3's continuous
// interpolators at N evenly-spaced stops; ColorBrewer sequential palettes use d3's
// pre-quantised N-class `scheme*` arrays (defined for 3..9 classes).
//
// Every one rises in lightness from low to high, so the classes keep their order
// for a colour-blind reader and in greyscale. Turbo, a rainbow, was dropped: its
// lightness rises and then falls, and it leans on red against green, so those
// readers could not tell which of two classes is the higher. A saved Turbo pick
// paints with the fallback ramp.
//
// The colours feed the ONE ChoroplethScale (#lib/choropleth) that drives the map
// `step` expression, the legend, and the histogram bars — so a palette switch
// repaints all three from a single source of truth. The CLASS COUNT is a separate,
// frontend-owned classification preference (see `#lib/choropleth/classification.js`):
// `paletteRamp(id, classes)` samples the chosen palette to exactly that many colours.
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

/** ColorBrewer Blues[7] — the built-in default ramp + the unknown-id fallback. */
export const CHOROPLETH_RAMP: readonly string[] = [
	'#eff3ff',
	'#c6dbef',
	'#9ecae1',
	'#6baed6',
	'#4292c6',
	'#2171b5',
	'#084594'
];

/** Class count for the swatch PREVIEW shown in the picker (the rendered map uses
 *  the user's chosen class count via `paletteRamp(id, classes)`). */
const PREVIEW_CLASSES = 7;

/** d3 continuous interpolators, by palette id. */
const INTERPOLATORS: Record<string, (t: number) => string> = {
	viridis: interpolateViridis,
	magma: interpolateMagma,
	inferno: interpolateInferno,
	plasma: interpolatePlasma,
	cividis: interpolateCividis
};

/** d3 ColorBrewer pre-quantised schemes (index by class count 3..9), by palette id. */
const SCHEMES: Record<string, readonly (readonly string[])[]> = {
	blues: schemeBlues,
	greens: schemeGreens,
	ylorrd: schemeYlOrRd,
	ylgnbu: schemeYlGnBu
};

/** Sample a d3 continuous interpolator into `n` evenly-spaced class colours. */
function sample(interpolator: (t: number) => string, n: number): string[] {
	if (n <= 1) return [interpolator(1)];
	return Array.from({ length: n }, (_, i) => interpolator(i / (n - 1)));
}

interface PaletteOption {
	id: string;
	label: string;
	/** Low → high preview class colours (length `PREVIEW_CLASSES`). */
	ramp: readonly string[];
}

/** The curated set offered in the picker (preview swatches at `PREVIEW_CLASSES`).
 *  The colormaps' own names stay as they are; a descriptive name is a message,
 *  read through a getter once the app's language is known. */
export const PALETTES: readonly PaletteOption[] = [
	{ id: 'viridis', label: 'Viridis', ramp: sample(interpolateViridis, PREVIEW_CLASSES) },
	{ id: 'magma', label: 'Magma', ramp: sample(interpolateMagma, PREVIEW_CLASSES) },
	{ id: 'inferno', label: 'Inferno', ramp: sample(interpolateInferno, PREVIEW_CLASSES) },
	{ id: 'plasma', label: 'Plasma', ramp: sample(interpolatePlasma, PREVIEW_CLASSES) },
	{ id: 'cividis', label: 'Cividis', ramp: sample(interpolateCividis, PREVIEW_CLASSES) },
	{
		id: 'blues',
		get label() {
			return m.palette_blues();
		},
		ramp: schemeBlues[PREVIEW_CLASSES]
	},
	{
		id: 'greens',
		get label() {
			return m.palette_greens();
		},
		ramp: schemeGreens[PREVIEW_CLASSES]
	},
	{
		id: 'ylorrd',
		get label() {
			return m.palette_ylorrd();
		},
		ramp: schemeYlOrRd[PREVIEW_CLASSES]
	},
	{
		id: 'ylgnbu',
		get label() {
			return m.palette_ylgnbu();
		},
		ramp: schemeYlGnBu[PREVIEW_CLASSES]
	}
];

/** The `classes`-colour ramp for a palette id, low→high. Continuous palettes are
 *  sampled to `classes`; ColorBrewer schemes use their `classes`-class array
 *  (clamped to the 3..9 range d3 provides). Unknown/missing id → the built-in Blues
 *  ramp (sampled), so a stale persisted id can never break the choropleth. */
export function paletteRamp(
	id: string | undefined,
	classes: number = PREVIEW_CLASSES
): readonly string[] {
	const k = Math.max(MIN_CLASSES, Math.min(MAX_CLASSES, Math.round(classes)));
	if (id && id in INTERPOLATORS) return sample(INTERPOLATORS[id], classes);
	if (id && id in SCHEMES) return SCHEMES[id][k];
	return CHOROPLETH_RAMP;
}
