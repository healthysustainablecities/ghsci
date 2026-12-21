<script lang="ts">
	// ProfileMap's MapLibre side, loaded on demand: the rasters in crisp squares under
	// the study-area line, and the pin over both.
	import type { Geometry } from 'geojson';
	import type { Map as MlMap, PaddingOptions } from 'maplibre-gl';
	import { CircleLayer, GeoJSONSource, LineLayer } from 'svelte-maplibre-gl';
	import type { ChoroplethScale } from '#lib/choropleth/index.js';
	import BaseMap from '#lib/components/map/BaseMap.svelte';
	import { featureCollectionBounds } from '#lib/components/map/bounds.js';
	import { fitMapToBbox } from '#lib/components/map/mapCamera.js';
	import ValueRasterLayer from '#lib/components/map/ValueRasterLayer.svelte';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { MAP_INK } from './profile.js';

	let {
		region,
		valueRaster,
		breaks,
		ramp,
		noResultRaster,
		pin,
		padding
	}: {
		region: Geometry;
		valueRaster: string;
		breaks: number[];
		ramp: string[];
		noResultRaster: string | null;
		pin: { lon: number; lat: number } | null;
		padding: number | PaddingOptions;
	} = $props();

	const OUTLINE = 'profile-region:line';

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

	$effect(() => {
		if (!map) return;
		const shown = map;
		// `ProfileMap` names the picture; the canvas would add a landmark called "Map".
		const canvas = shown.getCanvas();
		canvas.setAttribute('aria-hidden', 'true');
		canvas.removeAttribute('tabindex');
		// The reader cannot pan back to what a resize cut off.
		const fit = () => fitMapToBbox(shown, bounds, { padding });
		shown.on('resize', fit);
		return () => shown.off('resize', fit);
	});
</script>

<BaseMap
	bind:map
	contentBounds={bounds}
	autoFit
	autoFitOptions={{ padding }}
	fitKey="profile"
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
			hoverSlot="no-result"
			beforeId={OUTLINE}
		/>
	{/if}
	<ValueRasterLayer
		url={valueRaster}
		scale={scaleOf(breaks, ramp)}
		hoverSlot="value"
		beforeId={OUTLINE}
	/>
	{#if pin}
		<GeoJSONSource
			id="profile-pin"
			data={collection({ type: 'Point', coordinates: [pin.lon, pin.lat] })}
		>
			<CircleLayer
				id="profile-pin:circle"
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
