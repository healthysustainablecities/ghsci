<script lang="ts">
	// ProfileMap's MapLibre side, loaded on demand: the rasters in crisp squares under
	// the study-area line, the basemap's names over them, and the pin on top.
	import type { Geometry } from 'geojson';
	import type { Map as MlMap, PaddingOptions } from 'maplibre-gl';
	import { untrack } from 'svelte';
	import { CircleLayer, GeoJSONSource, LineLayer } from 'svelte-maplibre-gl';
	import type { ChoroplethScale } from '#lib/choropleth/index.js';
	import BaseMap from '#lib/components/map/BaseMap.svelte';
	import { featureCollectionBounds } from '#lib/components/map/bounds.js';
	import { fitMapToBbox } from '#lib/components/map/mapCamera.js';
	import ValueRasterLayer from '#lib/components/map/ValueRasterLayer.svelte';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { cardSide, MAP_INK } from './profile.js';

	let {
		region,
		valueRaster,
		breaks,
		ramp,
		noResultRaster,
		pin,
		padding,
		pinPadding
	}: {
		region: Geometry;
		valueRaster: string | null;
		breaks: number[];
		ramp: string[];
		noResultRaster: string | null;
		pin: { lon: number; lat: number } | null;
		padding: number | PaddingOptions;
		pinPadding: number | PaddingOptions;
	} = $props();

	const OUTLINE = 'profile-region:line';
	const PIN = 'profile-pin:circle';
	/** Streets and their names: some 600 m around the pin. */
	const PIN_ZOOM = 14.5;
	/** At that zoom the streets show through the squares. */
	const PIN_OPACITY = 0.6;

	let map = $state<MlMap | undefined>();
	const ink = $derived(MAP_INK[themeStore.resolved]);
	const collection = (geometry: Geometry) => ({
		type: 'FeatureCollection' as const,
		features: [{ type: 'Feature' as const, geometry, properties: {} }]
	});
	const outline = $derived(collection(region));
	const bounds = $derived(featureCollectionBounds(outline));
	// Fixed breaks, so the extent rules nothing.
	const scaleOf = (at: number[], colors: string[]): ChoroplethScale => ({
		breaks: at,
		colors,
		min: at[0] ?? 0,
		max: at.at(-1) ?? 0
	});

	/** The pin, where the map has something to show around it: not of an address
	 *  outside the study area. */
	const target = $derived(
		pin &&
			bounds &&
			pin.lon >= bounds[0] &&
			pin.lat >= bounds[1] &&
			pin.lon <= bounds[2] &&
			pin.lat <= bounds[3]
			? pin
			: null
	);
	/** The map is at the pin, not at the whole study area. */
	let near = $state(false);
	const opacity = $derived(near ? PIN_OPACITY : 1);
	function frame(shown: MlMap, animate: boolean): void {
		if (near && target) {
			const { lon, lat } = target;
			fitMapToBbox(shown, [lon - 1e-6, lat - 1e-6, lon + 1e-6, lat + 1e-6], {
				padding: pinPadding,
				maxZoom: PIN_ZOOM,
				animate
			});
		} else fitMapToBbox(shown, bounds, { padding, animate });
	}
	// To an address when it is found, and back when its card is closed.
	$effect(() => {
		if (!map) return;
		const shown = map;
		const at = target;
		untrack(() => {
			if (!at && !near) return;
			near = at !== null;
			frame(shown, true);
		});
	});

	$effect(() => {
		if (!map) return;
		const shown = map;
		// `ProfileMap` names the picture; the canvas would add a landmark called "Map".
		const canvas = shown.getCanvas();
		canvas.setAttribute('aria-hidden', 'true');
		canvas.removeAttribute('tabindex');
		// The reader cannot pan back to what a resize cut off.
		const fit = () => frame(shown, false);
		shown.on('resize', fit);
		return () => shown.off('resize', fit);
	});

	// The basemap's names, over the squares. At every change of the style: a theme flip
	// brings another basemap in under the map's own layers.
	$effect(() => {
		if (!map) return;
		const shown = map;
		const liftNames = () => {
			const order = shown.getLayersOrder();
			// Moving a layer changes the style again: none left under the line ends it.
			for (const id of order.slice(0, Math.max(order.indexOf(OUTLINE), 0))) {
				if (shown.getLayer(id)?.type !== 'symbol') continue;
				shown.moveLayer(id, shown.getLayer(PIN) ? PIN : undefined);
				// The dark basemap's own lettering is too dim to read on the colours.
				shown.setPaintProperty(id, 'text-color', ink.pin);
				shown.setPaintProperty(id, 'text-halo-color', ink.pinHalo);
				shown.setPaintProperty(id, 'text-halo-width', 1.5);
			}
		};
		liftNames();
		shown.on('styledata', liftNames);
		return () => shown.off('styledata', liftNames);
	});
</script>

<BaseMap
	bind:map
	contentBounds={bounds}
	autoFit
	autoFitOptions={{ padding }}
	fitOptions={{ padding }}
	fitKey="profile"
	showFitControl={target !== null}
	onFit={() => (near = false)}
	controlsSide={cardSide(region, target) === 'left' ? 'right' : 'left'}
	reveal
	interactive={false}
	compactAttribution={false}
	class="ghsci-profile-map absolute inset-0"
>
	<GeoJSONSource id="profile-region" data={outline}>
		<LineLayer id={OUTLINE} paint={{ 'line-color': ink.outline, 'line-width': 1.5 }} />
	</GeoJSONSource>
	{#if noResultRaster}
		<ValueRasterLayer
			url={noResultRaster}
			scale={scaleOf([], [ink.noResult])}
			{opacity}
			hoverSlot="no-result"
			beforeId={OUTLINE}
		/>
	{/if}
	{#if valueRaster}
		<ValueRasterLayer
			url={valueRaster}
			scale={scaleOf(breaks, ramp)}
			{opacity}
			hoverSlot="value"
			beforeId={OUTLINE}
		/>
	{/if}
	{#if pin}
		<GeoJSONSource
			id="profile-pin"
			data={collection({ type: 'Point', coordinates: [pin.lon, pin.lat] })}
		>
			<CircleLayer
				id={PIN}
				paint={{
					'circle-radius': 6,
					'circle-color': ink.pin,
					'circle-stroke-color': ink.pinHalo,
					'circle-stroke-width': 3
				}}
			/>
		</GeoJSONSource>
	{/if}
</BaseMap>

<style>
	/* The credit in the theme's colours. Here and not as utilities, which would ship
	   map rules in the app's one stylesheet, to pages with no map. */
	:global(.ghsci-profile-map .maplibregl-ctrl-attrib.maplibregl-ctrl) {
		background: color-mix(in oklab, var(--card) 80%, transparent);
		color: var(--card-foreground);
	}

	:global(.ghsci-profile-map .maplibregl-ctrl-attrib a) {
		color: var(--card-foreground);
	}
</style>
