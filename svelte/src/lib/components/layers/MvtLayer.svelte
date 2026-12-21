<script lang="ts">
	// One MVT-transport layer: a MapLibre vector-tile source pointed at the
	// backend's dynamic /tiles endpoint (DuckDB ST_AsMVT). MapLibre fetches tiles
	// on demand for the current viewport — no client-side fetch needed. The MVT
	// `source-layer` name is the type_slug. No GeoJSON-style clustering on vector
	// tiles (heavy point layers render as raw circles).
	//
	// The source's `maxzoom` comes from the MANIFEST, never a constant: a PMTiles
	// archive stops at the zoom tippecanoe built (z14 today), and claiming a deeper
	// ceiling makes MapLibre request tiles the archive lacks — so the layer vanishes
	// on zoom-in instead of overzooming the deepest zoom it actually has.
	import type { FilterSpecification } from 'maplibre-gl';
	import { browser } from '$app/env';
	import {
		VectorTileSource,
		FillLayer,
		LineLayer,
		CircleLayer,
		HeatmapLayer
	} from 'svelte-maplibre-gl';
	import { type LayerManifestEntry } from '#lib/api/layers.js';
	import { layerPaint, sourceZoomRange, tileSourceUrls } from './layerCatalog';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { ensurePmtilesProtocol } from './pmtilesProtocol';

	let {
		layer,
		version = null,
		filter
	}: {
		layer: LayerManifestEntry;
		version?: string | null;
		filter?: FilterSpecification;
	} = $props();
	if (browser) ensurePmtilesProtocol();

	// MapLibre fetches vector tiles in a Web Worker (no document base), so the
	// tile URL must be ABSOLUTE — a relative `/api/...` URL throws
	// "Failed to parse URL". The map subtree is client-only, so `origin` is safe.
	// ONE `tiles` list, PMTiles archive or dynamic route — never a `url` alongside
	// it, which MapLibre resolves in favour of the explicit option (see
	// `tileSourceUrls`).
	const tiles = $derived(browser ? tileSourceUrls(layer, window.location.origin, version) : []);

	const zoom = $derived(sourceZoomRange(layer));
	const paint = $derived(layerPaint(layer, prefsStore.prefs, themeStore.resolved));
</script>

{#if layer.tile_url_template}
	<!-- promoteId promotes the tile feature's `id` property to the MapLibre feature
		 id (per source-layer), so feature-state hover-highlight works on tile edges.
		 Deterministic layer ids mirror GeoJsonLayer so the hover controller hit-tests
		 the same scheme (layerCatalog.paintLayerIds). -->
	<VectorTileSource
		id={`mvt-${layer.id}`}
		{tiles}
		minzoom={zoom.minzoom}
		maxzoom={zoom.maxzoom}
		promoteId={{ [layer.type_slug]: 'id' }}
	>
		{#if layer.render_as === 'fill'}
			<FillLayer id={`${layer.id}:fill`} sourceLayer={layer.type_slug} paint={paint.fill.fill} />
			<LineLayer
				id={`${layer.id}:outline`}
				sourceLayer={layer.type_slug}
				paint={paint.fill.outline}
			/>
		{:else if layer.render_as === 'line'}
			<LineLayer id={`${layer.id}:line`} sourceLayer={layer.type_slug} paint={paint.line} />
		{:else}
			<!-- A layer with `detail_minzoom` (sample points) is a density shading below
				 it, where its points merge on screen and the tiles carry no ids to hover,
				 and dots from it. The shading fades out as the dots arrive. -->
			{#if paint.density && layer.detail_minzoom != null}
				<HeatmapLayer
					id={`${layer.id}:density`}
					sourceLayer={layer.type_slug}
					maxzoom={layer.detail_minzoom + 1}
					paint={paint.density}
					{filter}
				/>
			{/if}
			<CircleLayer
				id={`${layer.id}:circle`}
				sourceLayer={layer.type_slug}
				minzoom={layer.detail_minzoom ?? undefined}
				paint={paint.circle}
				{filter}
			/>
		{/if}
	</VectorTileSource>
{/if}
