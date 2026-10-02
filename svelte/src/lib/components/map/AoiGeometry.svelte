<script lang="ts">
	// The study area from geometry the caller already holds: the region preview
	// draws a draft that has no published layer to fetch. Same canonical paint as
	// `AoiLayer`, which fetches the published one: the boundary SOLID over a faint
	// fill, the acquisition halo DASHED beneath it.
	import type * as GeoJSON from 'geojson';
	import { FillLayer, GeoJSONSource, LineLayer } from 'svelte-maplibre-gl';
	import { resolveLayerStyle } from '#lib/components/layers/layerCatalog.js';
	import {
		aoiBufferLinePaint,
		aoiRegionFillPaint,
		aoiRegionLinePaint
	} from '#lib/components/map/aoi.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';

	let {
		regionGeometry = null,
		bufferGeometry = null
	}: {
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
	} = $props();

	const zoomScaling = $derived(prefsStore.prefs.zoomScaling);
	const regionStyle = $derived(resolveLayerStyle('region', undefined, prefsStore.prefs));

	function collection(geometry: GeoJSON.Geometry | null): GeoJSON.FeatureCollection {
		return {
			type: 'FeatureCollection',
			features: geometry ? [{ type: 'Feature', geometry, properties: {} }] : []
		};
	}
</script>

<GeoJSONSource id="aoi-buffer" data={collection(bufferGeometry)}>
	<LineLayer
		id="aoi-buffer:line"
		paint={aoiBufferLinePaint(zoomScaling, regionStyle, themeStore.resolved)}
	/>
</GeoJSONSource>
<GeoJSONSource id="aoi-region" data={collection(regionGeometry)}>
	<FillLayer id="aoi-region:fill" paint={aoiRegionFillPaint()} />
	<LineLayer
		id="aoi-region:line"
		paint={aoiRegionLinePaint(zoomScaling, regionStyle, themeStore.resolved)}
	/>
</GeoJSONSource>
