// Points of interest are drawn per category: one colour each, and a checklist that
// hides a category. The category list comes from the project's own POI features (the
// manifest's `categories`), never from a bundled file, because an operator can supply
// their own category set. Counts are deliberately absent: POIs are a data layer.
import type { ExpressionSpecification, FilterSpecification } from 'maplibre-gl';
import { schemeDark2, schemeTableau10 } from 'd3-scale-chromatic';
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

/** Colours for an operator's own categories: ColorBrewer Dark2, a qualitative scheme
 *  whose members are none of Tableau10's. */
const OPERATOR_PALETTE = schemeDark2;

/** A category's colour. A built-in owns a fixed Tableau10 colour, whatever else the
 *  project has; an operator's own categories, sorted by id, take the Dark2 colours in
 *  order (so they are stable for the same set). ponytail: past eight operator
 *  categories the palette cycles; add colours if a project ever has more. */
export function poiCategoryColor(categories: readonly PoiCategory[], id: string): string {
	const built = (BUILT_IN_POI_CATEGORIES as readonly string[]).indexOf(id);
	if (built >= 0) return schemeTableau10[built];
	const own = categories
		.map((c) => c.id)
		.filter((x) => !(BUILT_IN_POI_CATEGORIES as readonly string[]).includes(x))
		.sort();
	const i = own.indexOf(id);
	return i < 0 ? POI_FALLBACK_COLOR : OPERATOR_PALETTE[i % OPERATOR_PALETTE.length];
}

/** `circle-color`: a `match` on the feature's category. */
export function poiColorExpression(categories: readonly PoiCategory[]): ExpressionSpecification {
	const cases = categories.flatMap((c) => [c.id, poiCategoryColor(categories, c.id)]);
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
