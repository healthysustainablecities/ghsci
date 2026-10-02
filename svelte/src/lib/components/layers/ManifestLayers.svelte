<script lang="ts">
	// The pipeline's produced layers, rendered INSIDE an existing BaseMap.
	//
	// Extracted from LayerMap so the Analysis workspace can draw input layers and
	// indicator results in ONE map — following the same rule ArcGIS Map Viewer
	// applies, where analysis output lands in the same Layers pane as its inputs.
	// LayerMap is now just this plus a BaseMap of its own.
	//
	// Vector layers are declared declaratively via svelte-maplibre-gl. Hovering a
	// feature highlights it (feature-state) and — for layers with metadata (a static
	// tooltip descriptor, OR a choropleth's per-feature value, e.g. grid-cell
	// population) — shows it via `tooltipFor`; truly no-metadata layers (network,
	// sample points) highlight only.
	import type { Map as MlMap } from 'maplibre-gl';
	import { FeatureState, Popup } from 'svelte-maplibre-gl';
	import GeoJsonLayer from './GeoJsonLayer.svelte';
	import MvtLayer from './MvtLayer.svelte';
	import AoiLayer from '#lib/components/map/AoiLayer.svelte';
	import { CATALOG_BY_SLUG, paintLayerIds, tooltipFor } from './layerCatalog';
	import type { RenderKind } from './paint';
	import FeatureTooltip from '#lib/components/map/FeatureTooltip.svelte';
	import { createFeatureHover } from '#lib/components/map/featureHover.svelte.js';
	import type { LayerManifestEntry } from '#lib/api/layers.js';

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	let {
		projectId,
		map,
		layers,
		version = null,
		regionFetchable = true,
		regionFallbackGeometry = null,
		suppressTooltip = false
	}: {
		projectId: string;
		/** The map these layers mount into — owned by whichever BaseMap wraps us. */
		map: MlMap | undefined;
		layers: VisibleLayer[];
		version?: string | null;
		/** Forwarded to the region's AoiLayer. False while a subprocess holds the
		 *  project DB: the geojson endpoint 409s then, and this is the path that
		 *  actually asks for it during a rebuild — the manifest still serves the
		 *  PREVIOUS generation's entries, so the region layer is mounted and fetching
		 *  while the answer cannot be anything but a 409. */
		regionFetchable?: boolean;
		/** Forwarded to the region's AoiLayer — the boundary to draw when the fetch
		 *  above is off, so a rebuild does not blank the study area. */
		regionFallbackGeometry?: GeoJSON.Geometry | null;
		/** ponytail: the Analysis workspace runs a second, result-layer hover that owns
		 *  the map↔chart link, so it sets this while a result feature is hovered to keep
		 *  two popups off the screen at once. The two controllers hit-test disjoint
		 *  layer ids, so they otherwise coexist; unify them if a third layer kind
		 *  arrives and precedence starts to matter. */
		suppressTooltip?: boolean;
	} = $props();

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

	// Pyramid layers' aggregate zooms must not hover per-feature (blocks reuse a
	// member's real id); the manifest says where native features begin.
	const nativeBySlug = $derived(
		new Map(layers.map((l) => [l.type_slug, l.native_min_zoom ?? null]))
	);
	const hover = createFeatureHover(() => map, {
		interactiveLayerIds: () => interactiveLayerIds,
		sourceToSlug,
		nativeMinZoom: (slug) => nativeBySlug.get(slug)
	});
</script>

{#each ordered as layer (layer.type_slug)}
	{#if layer.visible}
		{#if layer.type_slug === 'region'}
			<!-- The region IS the AOI: render the canonical depiction — solid analysis
				 boundary + dashed acquisition halo — the SAME pair the Region settings
				 preview draws, instead of a generic single line. Turning Region on in the
				 input layers shows the whole depiction; there is no half a region. -->
			<AoiLayer
				{projectId}
				{version}
				enabled={regionFetchable}
				fallbackGeometry={regionFallbackGeometry}
			/>
		{:else if layer.transport === 'geojson'}
			<GeoJsonLayer {projectId} {layer} {version} />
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
	{#if tip && !suppressTooltip}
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
