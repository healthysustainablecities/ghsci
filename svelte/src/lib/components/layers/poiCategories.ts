// Points of interest are drawn per category: one colour each, and a checklist that
// hides a category. The category list comes from the project's own POI features (the
// manifest's `categories`), never from a bundled file, because an operator can supply
// their own category set. Counts are deliberately absent: POIs are a data layer.
import type { ExpressionSpecification, FilterSpecification } from 'maplibre-gl';
import { schemeTableau10 } from 'd3-scale-chromatic';
import type { LayerManifestEntry } from '#lib/api/layers.js';

export type PoiCategory = NonNullable<LayerManifestEntry['categories']>[number];

/** Colour for a category not in the list (a tile without the attribute). */
export const POI_FALLBACK_COLOR = '#9ca3af';

/** The built-in categories, in the order of `loaders/data/who_destinations.yaml`
 *  (a test keeps the two in step). Each owns a fixed colour, so `bar` is the same in
 *  every project whatever other categories it has. */
export const BUILT_IN_POI_CATEGORIES = [
	'fresh_food_market',
	'convenience',
	'pt_any',
	'restaurant',
	'cafe',
	'food_court',
	'fast_food',
	'pub',
	'bar'
] as const;

/** A category's colour, a function of its id alone: a built-in's own Tableau colour,
 *  or, for an operator's own category, a hue taken from a hash of the id. */
export function poiCategoryColor(id: string): string {
	const built = (BUILT_IN_POI_CATEGORIES as readonly string[]).indexOf(id);
	if (built >= 0) return schemeTableau10[built];
	let h = 0;
	for (const ch of id) h = (Math.imul(h, 31) + ch.charCodeAt(0)) >>> 0;
	return `hsl(${h % 360} 65% 45%)`;
}

/** `circle-color`: a `match` on the feature's category. */
export function poiColorExpression(categories: readonly PoiCategory[]): ExpressionSpecification {
	const cases = categories.flatMap((c) => [c.id, poiCategoryColor(c.id)]);
	return [
		'match',
		['get', 'category_id'],
		...cases,
		POI_FALLBACK_COLOR
	] as unknown as ExpressionSpecification;
}

/** Layer filter hiding the unticked categories; null (no filter) when none are. */
export function poiFilter(hidden: ReadonlySet<string>): FilterSpecification | null {
	if (hidden.size === 0) return null;
	return ['!', ['in', ['get', 'category_id'], ['literal', [...hidden]]]] as FilterSpecification;
}
