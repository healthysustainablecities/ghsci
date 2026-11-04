<script lang="ts" module>
	/** The fill layer's id: what the map's hover registers. */
	export const AREA_FILL = 'custom-areas:fill';
</script>

<script lang="ts">
	// The user's areas over the map, coloured by the chosen measure from the figures
	// in their own properties: `choroplethFillPaint`, as the grid, but GeoJSON and not
	// tiles, because a few areas need neither a pyramid nor a second tile engine.
	// Polygons that overlap get outlines only: stacked fills blend into a colour the
	// legend does not have.
	import type * as GeoJSON from 'geojson';
	import { FillLayer, GeoJSONSource, LineLayer } from 'svelte-maplibre-gl';
	import type { AreaFrame } from '#lib/components/analysis/areaModel.js';
	import { HOVER_ACCENT, choroplethFillPaint } from '#lib/components/layers/paint.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';

	let { frame }: { frame: AreaFrame } = $props();

	const OPACITY = 0.75;
	const OUTLINE_WIDTH = 1.2;

	const paint = $derived(
		choroplethFillPaint(
			frame.measure.slug,
			frame.scale,
			OPACITY,
			prefsStore.prefs.zoomScaling,
			themeStore.resolved
		)
	);
</script>

<!-- promoteId: the feature's `_id`, which hover highlighting addresses. -->
<GeoJSONSource
	id="custom-areas"
	data={frame.summary as unknown as GeoJSON.FeatureCollection}
	promoteId="_id"
>
	{#if !frame.summary.file_overlaps}
		<FillLayer id={AREA_FILL} paint={paint.fill} />
	{/if}
	<!-- Solid, not the grid's faint seam: a few polygons, and the outline may be all
		 there is. -->
	<LineLayer
		id="custom-areas:outline"
		paint={{ 'line-color': HOVER_ACCENT[themeStore.resolved], 'line-width': OUTLINE_WIDTH }}
	/>
</GeoJSONSource>
