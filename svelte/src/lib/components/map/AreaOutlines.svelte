<script module lang="ts">
	// Above this many areas the name labels are left off: hundreds of overlapping
	// labels bury the map and slow it, while the outlines still show every area.
	export const AREA_LABEL_LIMIT = 200;
</script>

<script lang="ts">
	// The user's custom areas on the settings preview: each outlined in the results
	// map's area paint and labelled by name, the ones that overlap another tinted
	// amber, and the parts that fall outside the study region greyed (they are cut
	// off before anything is counted). Each area is named once, on its largest piece;
	// smaller areas are named first, as they are the harder to tell apart, and a
	// label may move off its centre to make room for another.
	import type * as GeoJSON from 'geojson';
	import { FillLayer, GeoJSONSource, LineLayer, SymbolLayer } from 'svelte-maplibre-gl';
	import {
		AREA_OUTSIDE_FILL_PAINT,
		AREA_OVERLAP_FILL_PAINT,
		HOVER_ACCENT,
		areaOutlinePaint
	} from '#lib/components/layers/paint.js';
	import { areaLabelFeatures } from '#lib/components/map/areaLabels.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';

	let { areas, outside }: { areas: GeoJSON.FeatureCollection; outside: GeoJSON.FeatureCollection } =
		$props();

	const theme = $derived(themeStore.resolved);
	const labels = $derived(
		areas.features.length <= AREA_LABEL_LIMIT ? areaLabelFeatures(areas) : null
	);
</script>

<GeoJSONSource id="preview-areas-outside" data={outside}>
	<FillLayer id="preview-areas-outside:fill" paint={AREA_OUTSIDE_FILL_PAINT} />
</GeoJSONSource>
<GeoJSONSource id="preview-areas" data={areas}>
	<FillLayer
		id="preview-areas:overlap"
		filter={['==', ['get', 'overlaps'], true]}
		paint={AREA_OVERLAP_FILL_PAINT}
	/>
	<LineLayer id="preview-areas:outline" paint={areaOutlinePaint(theme)} />
</GeoJSONSource>
{#if labels}
	<GeoJSONSource id="preview-areas-labels" data={labels}>
		<SymbolLayer
			id="preview-areas:label"
			layout={{
				'text-field': ['get', 'name'],
				'text-font': ['Noto Sans Regular'],
				'text-size': 12,
				'text-max-width': 8,
				'symbol-sort-key': ['get', 'size'],
				'text-variable-anchor': ['center', 'top', 'bottom', 'left', 'right'],
				'text-radial-offset': 0.4
			}}
			paint={{
				// The outline's colour, haloed in the other theme's so it reads on the basemap.
				'text-color': HOVER_ACCENT[theme],
				'text-halo-color': HOVER_ACCENT[theme === 'dark' ? 'light' : 'dark'],
				'text-halo-width': 1.2
			}}
		/>
	</GeoJSONSource>
{/if}
