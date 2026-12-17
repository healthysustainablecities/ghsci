<script lang="ts">
	// One GeoJSON-transport layer: the MapLibre source + paint layers for it.
	// Mounted only while the layer is toggled on (the parent {#if}s it), so the
	// fetch is lazy by construction.
	//
	// The source is given the layer's URL, not its features: MapLibre's worker
	// fetches, parses and tiles it, so the page never holds or parses a layer of up
	// to `GEOJSON_MAX_FEATURES` (15,000, `layer_registry.py`; the manifest serves
	// anything larger as tiles). What the main thread still pays is MapLibre's own
	// (18_FRONTEND_ARCHITECTURE.md, Map and charts). The worker's request is
	// same-origin, so it carries the session cookie and the browser's HTTP cache
	// (the route's ETag, and the versioned URL's immutable `Cache-Control`) like any
	// API call; a refusal reaches BaseMap as the source's error, which sends a 401
	// to sign in.
	import type { FilterSpecification, GeoJSONSource as MaplibreGeoJSONSource } from 'maplibre-gl';
	import { browser } from '$app/env';
	import { GeoJSONSource, FillLayer, LineLayer, CircleLayer } from 'svelte-maplibre-gl';
	import { layersManifestQuery, type LayerManifestEntry } from '#lib/api/layers.js';
	import { shouldRetryQuery } from '#lib/api/submit.js';
	import { layerPaint } from './layerCatalog';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';

	let {
		projectId,
		layer,
		filter
	}: { projectId: string; layer: LayerManifestEntry; filter?: FilterSpecification } = $props();

	// Skip the fetch while a SUBPROCESS holds the project DB — the geojson endpoint
	// 409s for all of data preparation, so asking is guaranteed noise. Same reasoning
	// as AoiLayer's `enabled`, but read here rather than threaded down as a prop, so
	// every map that renders an input layer is covered without a caller having to
	// remember.
	//
	// NOT `compute_running`: an indicator or report run computes IN PROCESS and shares
	// the API's connection, so DuckDB MVCC serves these reads normally. Only the
	// cross-process ingest locks the file.
	//
	// The manifest shares this query's cache key with the page's own, so this costs no
	// request, and it polls every 2.5s while a run is live — the moment ingest ends the
	// gate opens and the layer fetches itself.
	const manifest = layersManifestQuery(() => projectId);
	// The manifest's own URL, versioned by the generation it describes. Absolute,
	// as the worker has no document to resolve a relative one against.
	const url = $derived(
		browser && layer.geojson_url && !manifest.data?.pipeline_running
			? new URL(layer.geojson_url, window.location.origin).href
			: null
	);

	// One retry for a dropped connection or a 5xx, the read contract every query
	// has (`shouldRetryQuery`); a 4xx is final, and BaseMap reports it.
	let source = $state<MaplibreGeoJSONSource>();
	$effect(() => {
		if (!source || !url) return;
		const loading = source;
		const reload = url;
		let failures = 0;
		let timer: ReturnType<typeof setTimeout> | undefined;
		const onError = (event: { error?: unknown }) => {
			if (!shouldRetryQuery(failures++, event.error)) return;
			timer = setTimeout(() => loading.setData(reload), 1_000);
		};
		loading.on('error', onError);
		return () => {
			loading.off('error', onError);
			clearTimeout(timer);
		};
	});

	// The shared paint builder (MvtLayer's too).
	const paint = $derived(layerPaint(layer, prefsStore.prefs, themeStore.resolved));
</script>

{#if url}
	<!-- promoteId='_id' makes the feature's `_id` (its uuid) the MapLibre feature
		 id, so `feature-state` hover-highlight + tooltip lookups have a stable key.
		 Deterministic layer ids ({slug}:fill|outline|circle) let the hover
		 controller hit-test exactly these layers (see layerCatalog.paintLayerIds). -->
	<GeoJSONSource id={layer.type_slug} data={url} promoteId="_id" bind:source>
		{#if layer.render_as === 'fill'}
			<FillLayer id={`${layer.type_slug}:fill`} paint={paint.fill.fill} />
			<LineLayer id={`${layer.type_slug}:outline`} paint={paint.fill.outline} />
		{:else if layer.render_as === 'line'}
			<LineLayer id={`${layer.type_slug}:line`} paint={paint.line} />
		{:else}
			<CircleLayer id={`${layer.type_slug}:circle`} paint={paint.circle} {filter} />
		{/if}
	</GeoJSONSource>
{/if}
