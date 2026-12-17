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

/** A category's colour: its place in the (label-sorted) list, cycling past ten. */
export function poiCategoryColor(categories: readonly PoiCategory[], id: string): string {
	const i = categories.findIndex((c) => c.id === id);
	return i < 0 ? POI_FALLBACK_COLOR : schemeTableau10[i % schemeTableau10.length];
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
