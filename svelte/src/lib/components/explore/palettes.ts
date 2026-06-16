// Industry-standard choropleth palettes the user can pick in Preferences → Map
// appearance. Each ramp is 5 class-colours (matching CHOROPLETH_RAMP.length / the
// legend's class count). Perceptual palettes (Viridis…Turbo) are sampled from d3's
// continuous interpolators at 5 evenly-spaced stops; ColorBrewer sequential
// palettes use d3's pre-quantised 5-class `scheme*` arrays. Computed once at module
// load.
//
// The colours feed the ONE ChoroplethScale (paint.ts) that drives the map `step`
// expression, the legend, and the histogram bars — so a palette switch repaints all
// three from a single source of truth. (`interpolate*` returns a hex or `rgb()`
// string; both are valid MapLibre colours / CSS, like the existing hex ramp.)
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
import { CHOROPLETH_RAMP } from './paint';

/** Class count for every palette (the legend + map step expression use this). */
const CLASSES = CHOROPLETH_RAMP.length;

/** Sample a d3 continuous interpolator into `CLASSES` evenly-spaced class colours. */
function sample(interpolator: (t: number) => string): string[] {
	return Array.from({ length: CLASSES }, (_, i) => interpolator(i / (CLASSES - 1)));
}

export interface PaletteOption {
	id: string;
	label: string;
	/** Low → high class colours (length `CLASSES`). */
	ramp: readonly string[];
}

/** The curated set offered in the picker. `blues` reproduces the historical default
 *  (`schemeBlues[5]` is byte-identical to `CHOROPLETH_RAMP`). */
export const PALETTES: readonly PaletteOption[] = [
	{ id: 'viridis', label: 'Viridis', ramp: sample(interpolateViridis) },
	{ id: 'magma', label: 'Magma', ramp: sample(interpolateMagma) },
	{ id: 'inferno', label: 'Inferno', ramp: sample(interpolateInferno) },
	{ id: 'plasma', label: 'Plasma', ramp: sample(interpolatePlasma) },
	{ id: 'cividis', label: 'Cividis', ramp: sample(interpolateCividis) },
	{ id: 'turbo', label: 'Turbo', ramp: sample(interpolateTurbo) },
	{ id: 'blues', label: 'Blues', ramp: schemeBlues[CLASSES] },
	{ id: 'greens', label: 'Greens', ramp: schemeGreens[CLASSES] },
	{ id: 'ylorrd', label: 'Yellow → Red', ramp: schemeYlOrRd[CLASSES] },
	{ id: 'ylgnbu', label: 'Yellow → Green → Blue', ramp: schemeYlGnBu[CLASSES] }
];

export const DEFAULT_PALETTE_ID = 'viridis';

const BY_ID: Record<string, PaletteOption> = Object.fromEntries(PALETTES.map((p) => [p.id, p]));

/** The 5-colour ramp for a palette id; falls back to the built-in Blues ramp for an
 *  unknown/missing id (so a stale persisted id can never break the choropleth). */
export function paletteRamp(id: string | undefined): readonly string[] {
	return (id && BY_ID[id]?.ramp) || CHOROPLETH_RAMP;
}
