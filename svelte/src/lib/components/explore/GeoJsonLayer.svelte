<script lang="ts">
	// One GeoJSON-transport layer: owns its own lazy fetch and renders the
	// MapLibre source + paint layers for it. Mounted only while the layer is
	// toggled on (the parent {#if}s it), so the query is lazy by construction and
	// its result stays cached for instant re-show.
	import { GeoJSONSource, FillLayer, LineLayer, CircleLayer } from 'svelte-maplibre-gl';
	import { layerGeojsonQuery, type LayerManifestEntry } from '$lib/api/layers';

	let { projectId, layer }: { projectId: string; layer: LayerManifestEntry } = $props();

	const features = layerGeojsonQuery(
		() => projectId,
		() => layer.type_slug
	);
</script>

{#if features.data}
	<GeoJSONSource id={layer.type_slug} data={features.data}>
		{#if layer.render_as === 'fill'}
			<FillLayer paint={{ 'fill-color': layer.color, 'fill-opacity': 0.25 }} />
			<LineLayer paint={{ 'line-color': layer.color, 'line-width': 1 }} />
		{:else if layer.render_as === 'line'}
			<LineLayer paint={{ 'line-color': layer.color, 'line-width': 2 }} />
		{:else}
			<CircleLayer
				paint={{ 'circle-color': layer.color, 'circle-radius': 4, 'circle-opacity': 0.85 }}
			/>
		{/if}
	</GeoJSONSource>
{/if}
