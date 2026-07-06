<script lang="ts">
	// One MVT-transport layer: a MapLibre vector-tile source pointed at the
	// backend's dynamic /tiles endpoint (DuckDB ST_AsMVT). MapLibre fetches tiles
	// on demand for the current viewport — no client-side fetch needed. The MVT
	// `source-layer` name is the type_slug. No GeoJSON-style clustering on vector
	// tiles (heavy point layers render as raw circles).
	import { browser } from '$app/environment';
	import { VectorTileSource, FillLayer, LineLayer, CircleLayer } from 'svelte-maplibre-gl';
	import { type LayerManifestEntry } from '$lib/api/layers';
	import { layerPaint, layerFilter } from './layerCatalog';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { projectStore } from '$lib/stores/project.svelte';

	let { layer, version = null }: { layer: LayerManifestEntry; version?: string | null } = $props();

	// MapLibre fetches vector tiles in a Web Worker (no document base), so the
	// tile URL must be ABSOLUTE — a relative `/api/...` URL throws
	// "Failed to parse URL". The map subtree is client-only, so `origin` is safe.
	const tiles = $derived(
		browser && layer.tile_url_template
			? [
					window.location.origin +
						layer.tile_url_template +
						(version ? `?v=${encodeURIComponent(version)}` : '')
				]
			: []
	);

	// Same shared `layerPaint` builder as GeoJsonLayer. MVT tiles bake each feature's
	// choropleth value in under `attribute` for the `step` paint, but a tile is a
	// viewport SUBSET — so classification breaks come from the layer's global value
	// summary on the manifest (`choropleth_stats.percentiles`), exactly as for the
	// geojson transport. Reading the reactive store keeps it live.
	const values = $derived(layer.choropleth_stats?.percentiles ?? []);
	const paint = $derived(layerPaint(layer, prefsStore.prefs, values));

	// Population-threshold DISPLAY filter (same predicate as GeoJsonLayer); hides
	// sub-threshold cells on the Population choropleth. Data stays complete.
	const filter = $derived(layerFilter(layer, projectStore.config.population?.threshold));
</script>

{#if layer.tile_url_template}
	<!-- promoteId promotes the tile feature's `id` property to the MapLibre feature
		 id (per source-layer), so feature-state hover-highlight works on tile edges.
		 Deterministic layer ids mirror GeoJsonLayer so the hover controller hit-tests
		 the same scheme (layerCatalog.paintLayerIds). -->
	<VectorTileSource
		id={`mvt-${layer.type_slug}`}
		{tiles}
		minzoom={0}
		maxzoom={22}
		promoteId={{ [layer.type_slug]: 'id' }}
	>
		{#if layer.render_as === 'fill'}
			<FillLayer
				id={`${layer.type_slug}:fill`}
				sourceLayer={layer.type_slug}
				paint={paint.choropleth?.fill ?? paint.fill.fill}
				{filter}
			/>
			<LineLayer
				id={`${layer.type_slug}:outline`}
				sourceLayer={layer.type_slug}
				paint={paint.choropleth?.outline ?? paint.fill.outline}
				{filter}
			/>
		{:else if layer.render_as === 'line'}
			<LineLayer id={`${layer.type_slug}:line`} sourceLayer={layer.type_slug} paint={paint.line} />
		{:else}
			<CircleLayer
				id={`${layer.type_slug}:circle`}
				sourceLayer={layer.type_slug}
				paint={paint.circle}
			/>
		{/if}
	</VectorTileSource>
{/if}
