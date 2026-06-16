<script lang="ts">
	// Single MapLibre map for the Explore view: a shared vector basemap with one
	// source +
	// paint layers per visible pipeline layer, drawn back-to-front by z_index.
	// Vector layers are declared declaratively via svelte-maplibre-gl. Hovering a
	// feature highlights it (feature-state) and — for layers with metadata (a static
	// tooltip descriptor, OR a choropleth's per-feature value, e.g. grid-cell
	// population) — shows it via `tooltipFor`; truly no-metadata layers (network,
	// sample points) highlight only. The hover machinery is the reusable map/ module.
	import 'maplibre-gl/dist/maplibre-gl.css';
	import type { Map as MlMap } from 'maplibre-gl';
	import { MapLibre, FeatureState, Popup } from 'svelte-maplibre-gl';
	import { BASEMAP_STYLE_URL } from '$lib/components/map/basemap';
	import GeoJsonLayer from './GeoJsonLayer.svelte';
	import MvtLayer from './MvtLayer.svelte';
	import AoiLayer from '$lib/components/map/AoiLayer.svelte';
	import { CATALOG_BY_SLUG, paintLayerIds, tooltipFor } from './layerCatalog';
	import type { RenderKind } from './paint';
	import FeatureTooltip from '$lib/components/map/FeatureTooltip.svelte';
	import { createFeatureHover } from '$lib/components/map/featureHover.svelte';
	import type { LayerManifestEntry } from '$lib/api/layers';

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	let {
		projectId,
		layers,
		bbox = null,
		version = null
	}: {
		projectId: string;
		layers: VisibleLayer[];
		bbox?: [number, number, number, number] | null;
		version?: string | null;
	} = $props();

	let map = $state<MlMap>();

	// Fit to the region bbox once per (project, region): re-fit when the project
	// switches or its region changes, but not on incidental re-renders, so the
	// user's pan/zoom within a project is preserved. A plain one-shot boolean would
	// freeze the camera on the first project — a *warm* switch (the target's
	// manifest is already cached, so the Explore page never unmounts this map)
	// updates `bbox` but would never re-fit.
	let fittedKey: string | null = null;
	$effect(() => {
		if (!map || !bbox) return;
		const key = `${projectId}:${bbox.join(',')}`;
		if (fittedKey === key) return;
		map.fitBounds(
			[
				[bbox[0], bbox[1]],
				[bbox[2], bbox[3]]
			],
			{ padding: 40, maxZoom: 14, animate: false }
		);
		fittedKey = key;
	});

	// Back-to-front: lower z_index drawn first (polygons under points/lines).
	const ordered = $derived([...layers].sort((a, b) => a.z_index - b.z_index));

	// Every visible layer is hover-interactive. Its paint-layer ids (the same scheme
	// GeoJsonLayer/MvtLayer assign) are exactly what the controller hit-tests.
	const interactiveLayerIds = $derived(
		ordered
			.filter((l) => l.visible)
			.flatMap((l) => paintLayerIds(l.type_slug, l.render_as as RenderKind))
	);

	// Our GeoJSON source id IS the slug; MVT is `mvt-${slug}`. (The hit-test is
	// already limited to our layers, so every source here is one of ours.)
	const sourceToSlug = (s: string) => (s.startsWith('mvt-') ? s.slice(4) : s);

	const hover = createFeatureHover(() => map, {
		interactiveLayerIds: () => interactiveLayerIds,
		sourceToSlug
	});
</script>

<MapLibre
	bind:map
	style={BASEMAP_STYLE_URL}
	class="h-full w-full"
	center={[0, 20]}
	zoom={1}
	onerror={(e) => console.error('Map error:', e.error)}
>
	{#each ordered as layer (layer.type_slug)}
		{#if layer.visible}
			{#if layer.type_slug === 'region'}
				<!-- The region IS the AOI: render the canonical depiction (solid
					 boundary + dashed buffer) instead of a generic single line. -->
				<AoiLayer {projectId} />
			{:else if layer.transport === 'geojson'}
				<GeoJsonLayer {projectId} {layer} />
			{:else if layer.transport === 'mvt'}
				<MvtLayer {layer} {version} />
			{/if}
		{/if}
	{/each}

	{#if hover.current}
		{@const h = hover.current}
		{@const hl = ordered.find((l) => l.type_slug === h.slug)}
		{@const tip = hl ? tooltipFor(hl) : null}
		<!-- Highlight the hovered feature via feature-state, keyed so the prior one
			 clears on change. Only features with a stable id can be highlighted. -->
		{#if h.id != null}
			{#key `${h.source}:${h.id}`}
				<FeatureState
					source={h.source}
					sourceLayer={h.sourceLayer}
					id={h.id}
					state={{ hover: true }}
				/>
			{/key}
		{/if}
		<!-- Tooltip only for layers that declare a descriptor; the rest highlight only. -->
		{#if tip}
			<Popup
				lnglat={h.lngLat}
				closeButton={false}
				closeOnClick={false}
				offset={12}
				class="ghsci-tooltip-popup"
			>
				<FeatureTooltip
					descriptor={tip}
					properties={h.properties}
					fallbackTitle={CATALOG_BY_SLUG[h.slug]?.name ?? ''}
				/>
			</Popup>
		{/if}
	{/if}
</MapLibre>

<style>
	/* The hover tooltip must not eat pointer events, or moving onto it fires the
	   map's mouseout and the tooltip flickers — let the cursor pass through. */
	:global(.ghsci-tooltip-popup) {
		pointer-events: none;
	}
	/* Neutralize MapLibre's default popup chrome (white box + padding + tip) — the
	   FeatureTooltip card carries its own themed background, border and shadow, so
	   it stays readable on the app's dark theme. */
	:global(.ghsci-tooltip-popup .maplibregl-popup-content) {
		background: transparent;
		padding: 0;
		border-radius: 0;
		box-shadow: none;
	}
	:global(.ghsci-tooltip-popup .maplibregl-popup-tip) {
		display: none;
	}
</style>
