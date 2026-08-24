// Opacity carries EVERY visibility rule on the results choropleth.
//
// A layer `filter` cannot read feature-state — filters are evaluated in the worker,
// which has no state — so what used to be a filter (hide features with no value,
// hide empty population cells) has to be an opacity-0 branch instead. That puts four
// concerns in one expression: is it shown at all, is it inside the chart's brushed
// range, is it hovered, and is a newer metric loading.
//
// This lives outside the component because the branch order is load-bearing and got
// it wrong once already, in a way that silently painted every empty cell on the
// population-density map.
import type { ExpressionSpecification } from 'maplibre-gl';
import { presentOf, valueOf, type ValueRef } from '$lib/components/explore/paint';

/** The chart's brushed range, or null when nothing is brushed. */
export type ValueRange = [number, number] | null;

export type OpacityOptions = {
	/**
	 * Where the metric's value lives. Always EXPLICIT — no bare string — because
	 * `paint.ts` reads a bare string as a tile property while this module used to
	 * read one as feature-state, and a silent disagreement about that is exactly the
	 * class of bug this parameter caused: with the value baked into the tile, nothing
	 * populates feature-state, so `['feature-state', attr]` made `shown` false for
	 * every feature and painted the whole choropleth at opacity 0.
	 */
	attr: ValueRef;
	range: ValueRange;
	/** Global multiplier — < 1 dims the whole surface while a newer metric loads. */
	dim?: number;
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
	range,
	dim = 1,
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

	const inRange = range
		? ([
				'case',
				['all', ['>=', value, range[0]], ['<=', value, range[1]]],
				base * dim,
				0.1 * dim
			] as unknown as ExpressionSpecification)
		: base * dim;

	return [
		'case',
		// FIRST: `['to-number', null]` is 0, so a feature with no value would be read
		// as a zero-valued one by every numeric branch below.
		['!', shown],
		0,
		['boolean', ['feature-state', 'hover'], false],
		dim,
		inRange
	] as unknown as ExpressionSpecification;
}
