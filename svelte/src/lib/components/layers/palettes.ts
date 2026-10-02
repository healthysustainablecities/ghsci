// Industry-standard choropleth palettes the user can pick in Preferences → Map
// appearance. Perceptual palettes (Viridis…Turbo) are sampled from d3's continuous
// interpolators at N evenly-spaced stops; ColorBrewer sequential palettes use d3's
// pre-quantised N-class `scheme*` arrays (defined for 3..9 classes).
//
// The colours feed the ONE ChoroplethScale (#lib/choropleth) that drives the map
// `step` expression, the legend, and the histogram bars — so a palette switch
// repaints all three from a single source of truth. The CLASS COUNT is a separate,
// frontend-owned classification preference (see `#lib/choropleth/classification.js`):
// `paletteRamp(id, classes)` samples the chosen palette to exactly that many colours.
import {
	interpolateViridis,
	interpolateMagma,
	interpolateInferno,
	interpolatePlasma,
	interpolateCividis,
	interpolateTurbo,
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
	cividis: interpolateCividis,
	turbo: interpolateTurbo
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

export interface PaletteOption {
	id: string;
	label: string;
	/** Low → high preview class colours (length `PREVIEW_CLASSES`). */
	ramp: readonly string[];
}

/** The curated set offered in the picker (preview swatches at `PREVIEW_CLASSES`). */
export const PALETTES: readonly PaletteOption[] = [
	{ id: 'viridis', label: 'Viridis', ramp: sample(interpolateViridis, PREVIEW_CLASSES) },
	{ id: 'magma', label: 'Magma', ramp: sample(interpolateMagma, PREVIEW_CLASSES) },
	{ id: 'inferno', label: 'Inferno', ramp: sample(interpolateInferno, PREVIEW_CLASSES) },
	{ id: 'plasma', label: 'Plasma', ramp: sample(interpolatePlasma, PREVIEW_CLASSES) },
	{ id: 'cividis', label: 'Cividis', ramp: sample(interpolateCividis, PREVIEW_CLASSES) },
	{ id: 'turbo', label: 'Turbo', ramp: sample(interpolateTurbo, PREVIEW_CLASSES) },
	{ id: 'blues', label: 'Blues', ramp: schemeBlues[PREVIEW_CLASSES] },
	{ id: 'greens', label: 'Greens', ramp: schemeGreens[PREVIEW_CLASSES] },
	{ id: 'ylorrd', label: 'Yellow → Red', ramp: schemeYlOrRd[PREVIEW_CLASSES] },
	{ id: 'ylgnbu', label: 'Yellow → Green → Blue', ramp: schemeYlGnBu[PREVIEW_CLASSES] }
];

export const DEFAULT_PALETTE_ID = 'viridis';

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
