<script lang="ts">
	// One GeoJSON-transport layer: owns its own lazy fetch and renders the
	// MapLibre source + paint layers for it. Mounted only while the layer is
	// toggled on (the parent {#if}s it), so the query is lazy by construction and
	// its result stays cached for instant re-show.
	import { GeoJSONSource, FillLayer, LineLayer, CircleLayer } from 'svelte-maplibre-gl';
	import {
		layerGeojsonQuery,
		layersManifestQuery,
		type LayerManifestEntry
	} from '#lib/api/layers.js';
	import { layerPaint, layerFilter, displayedValues, resolveDisplayCutoff } from './layerCatalog';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	let {
		projectId,
		layer,
		version = null
	}: { projectId: string; layer: LayerManifestEntry; version?: string | null } = $props();

	// Skip the fetch while a SUBPROCESS holds the project DB — the geojson endpoint
	// 409s for all of data preparation, so asking is guaranteed noise: three retries
	// per visible layer that cannot succeed. Same reasoning as AoiLayer's `enabled`,
	// but read here rather than threaded down as a prop, so every map that renders an
	// input layer is covered without a caller having to remember.
	//
	// NOT `compute_running`: an indicator or report run computes IN PROCESS and shares
	// the API's connection, so DuckDB MVCC serves these reads normally. Only the
	// cross-process ingest locks the file.
	//
	// The manifest shares this query's cache key with the page's own, so this costs no
	// request, and it polls every 2.5s while a run is live — the moment ingest ends the
	// gate opens and the layer fetches itself.
	const manifest = layersManifestQuery(() => projectId);
	const features = layerGeojsonQuery(
		() => projectId,
		() => layer.type_slug,
		() => !manifest.data?.pipeline_running,
		() => version
	);

	// FILTER FIRST, THEN CLASSIFY. The display cutoff (per-layer policy + live config)
	// is resolved ONCE and drives both twins: `displayedValues` filters the manifest's
	// global value summary (`choropleth_stats.percentiles`) BEFORE classification, and
	// `layerFilter` hides the same cells on the map — so the classified domain and the
	// rendered domain always agree. Classification stays CLIENT-side + transport-agnostic
	// (geojson + MVT classify identically). Reading the config reactively means editing
	// the threshold re-classifies + re-filters live; the underlying data stays complete.
	const cutoff = $derived(resolveDisplayCutoff(layer, projectStore.config));
	const values = $derived(displayedValues(layer.choropleth_stats?.percentiles ?? [], cutoff));

	// All paint comes from the shared `layerPaint` builder (same derivation drives
	// MvtLayer). It is FILTER-BLIND — it classifies whatever `values` it is handed.
	const paint = $derived(layerPaint(layer, prefsStore.prefs, values, themeStore.resolved));
	const filter = $derived(layerFilter(layer, cutoff));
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
