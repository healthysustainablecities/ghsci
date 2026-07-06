<script lang="ts">
	// One GeoJSON-transport layer: owns its own lazy fetch and renders the
	// MapLibre source + paint layers for it. Mounted only while the layer is
	// toggled on (the parent {#if}s it), so the query is lazy by construction and
	// its result stays cached for instant re-show.
	import { GeoJSONSource, FillLayer, LineLayer, CircleLayer } from 'svelte-maplibre-gl';
	import { layerGeojsonQuery, type LayerManifestEntry } from '$lib/api/layers';
	import { layerPaint, layerFilter } from './layerCatalog';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { projectStore } from '$lib/stores/project.svelte';

	let { projectId, layer }: { projectId: string; layer: LayerManifestEntry } = $props();

	const features = layerGeojsonQuery(
		() => projectId,
		() => layer.type_slug
	);

	// A choropleth layer classifies CLIENT-side from the layer's global value
	// distribution summary (`choropleth_stats.percentiles`) carried on the manifest —
	// transport-agnostic, so geojson + MVT classify identically (the loaded geometry
	// carries per-feature values only for the `step` paint + tooltip, not the global
	// set). `layerPaint` builds the scale (method + class count + palette) the map
	// paints — the SAME scale the legend derives from the same summary.
	const values = $derived(layer.choropleth_stats?.percentiles ?? []);

	// All paint comes from the shared `layerPaint` builder (the same derivation
	// drives MvtLayer). Reading the reactive store inside the $derived means a
	// preference change (palette / classification) re-applies on the map live
	// (RawLayer diffs the paint object and calls setPaintProperty).
	const paint = $derived(layerPaint(layer, prefsStore.prefs, values));

	// Population-threshold DISPLAY filter: hides sub-threshold cells on the
	// Population choropleth only. Reads the config reactively → repaints live; the
	// underlying data stays complete.
	const filter = $derived(layerFilter(layer, projectStore.config.population?.threshold));
</script>

{#if features.data}
	<!-- promoteId='_id' makes the feature's `_id` (its uuid) the MapLibre feature
		 id, so `feature-state` hover-highlight + tooltip lookups have a stable key.
		 Deterministic layer ids ({slug}:fill|outline|circle) let the hover
		 controller hit-test exactly these layers (see layerCatalog.paintLayerIds). -->
	<GeoJSONSource id={layer.type_slug} data={features.data} promoteId="_id">
		{#if layer.render_as === 'fill'}
			<FillLayer
				id={`${layer.type_slug}:fill`}
				paint={paint.choropleth?.fill ?? paint.fill.fill}
				{filter}
			/>
			<LineLayer
				id={`${layer.type_slug}:outline`}
				paint={paint.choropleth?.outline ?? paint.fill.outline}
				{filter}
			/>
		{:else if layer.render_as === 'line'}
			<LineLayer id={`${layer.type_slug}:line`} paint={paint.line} />
		{:else}
			<CircleLayer id={`${layer.type_slug}:circle`} paint={paint.circle} />
		{/if}
	</GeoJSONSource>
{/if}
