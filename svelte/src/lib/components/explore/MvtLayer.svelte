<script lang="ts">
	// One MVT-transport layer: a MapLibre vector-tile source pointed at the
	// backend's dynamic /tiles endpoint (DuckDB ST_AsMVT). MapLibre fetches tiles
	// on demand for the current viewport — no client-side fetch needed. The MVT
	// `source-layer` name is the type_slug. No GeoJSON-style clustering on vector
	// tiles (heavy point layers render as raw circles).
	import { browser } from '$app/environment';
	import { VectorTileSource, FillLayer, LineLayer, CircleLayer } from 'svelte-maplibre-gl';
	import type { LayerManifestEntry } from '$lib/api/layers';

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
</script>

{#if layer.tile_url_template}
	<VectorTileSource id={`mvt-${layer.type_slug}`} {tiles} minzoom={0} maxzoom={22}>
		{#if layer.render_as === 'fill'}
			<FillLayer
				sourceLayer={layer.type_slug}
				paint={{ 'fill-color': layer.color, 'fill-opacity': 0.25 }}
			/>
			<LineLayer
				sourceLayer={layer.type_slug}
				paint={{ 'line-color': layer.color, 'line-width': 1 }}
			/>
		{:else if layer.render_as === 'line'}
			<LineLayer
				sourceLayer={layer.type_slug}
				paint={{ 'line-color': layer.color, 'line-width': 1.5 }}
			/>
		{:else}
			<CircleLayer
				sourceLayer={layer.type_slug}
				paint={{ 'circle-color': layer.color, 'circle-radius': 3, 'circle-opacity': 0.85 }}
			/>
		{/if}
	</VectorTileSource>
{/if}
