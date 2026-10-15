// Opacity carries the results choropleth's visibility rules: is a feature shown at
// all (it has a value, at or above the display floor), and is it hovered. Hover is
// feature-state, which a layer `filter` cannot read (filters run in the worker), so
// both ride one opacity expression. Dimming the surface while a newer metric loads
// is NOT one of them: it is layer-wide, so it rides `fill-layer-opacity`, which
// MapLibre applies without re-evaluating this per-feature expression (and so
// without re-laying out every tile on a switch).
//
// This lives outside the component because the branch order is load-bearing and got
// it wrong once already, in a way that silently painted every empty cell on the
// population-density map.
import type { ExpressionSpecification } from 'maplibre-gl';
import { presentOf, valueOf } from '#lib/components/layers/paint.js';

export type OpacityOptions = {
	/** The tile attribute carrying the metric's value. */
	attr: string;
	/** Opacity of a fully-shown feature (fills sit under 1 so the basemap reads). */
	base?: number;
	/**
	 * Floor below which a feature is treated as EMPTY rather than low, in the
	 * metric's own units. `null`/omitted paints every valued feature.
	 *
	 * Population density only, and it is a claim about the data: the population
	 * grid is modelled, so an unpopulated cell comes back as 0 — 13% of them — or
	 * as interpolation dust like 0.0008 people/km², which over a ~78 m cell is
	 * eight millionths of a person. Both are empty ground, and painting them makes
	 * the whole region read as inhabited. The floor stays deliberately at "less
	 * than one person per km²" so it only removes that dust: a cell has to be
	 * empty by any reading to disappear. Raising it to a whole person PER CELL
	 * (~166 people/km² here) would hide a third of the map, including places
	 * people actually live.
	 */
	hideBelow?: number | null;
};

export function choroplethOpacityExpr({
	attr,
	base = 0.85,
	hideBelow = null
}: OpacityOptions): ExpressionSpecification {
	// Same two helpers the colour expression uses, so opacity and colour can never
	// disagree about which features have a value or what that value is.
	const value = valueOf(attr);
	const hasValue = presentOf(attr);
	const shown = (hideBelow == null
		? hasValue
		: ['all', hasValue, ['>=', value, hideBelow]]) as unknown as ExpressionSpecification;

	return [
		'case',
		// FIRST: `['to-number', null]` is 0, so a feature with no value would be read
		// as a zero-valued one by every numeric branch below.
		['!', shown],
		0,
		['boolean', ['feature-state', 'hover'], false],
		1,
		base
	] as unknown as ExpressionSpecification;
}
