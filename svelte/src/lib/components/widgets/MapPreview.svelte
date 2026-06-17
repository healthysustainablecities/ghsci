<script lang="ts">
	import { onMount } from 'svelte';
	import 'maplibre-gl/dist/maplibre-gl.css';
	import type * as GeoJSON from 'geojson';
	import type { GeoJSONSource, Map as MlMap } from 'maplibre-gl';
	import { cn } from '$lib/utils';
	import { BASEMAP_STYLE_URL } from '$lib/components/map/basemap';
	import {
		aoiBufferLinePaint,
		aoiRegionFillPaint,
		aoiRegionLinePaint
	} from '$lib/components/map/aoi';

	// AOI map preview: draws the project region on the shared basemap as the
	// canonical AOI depiction — the real boundary SOLID, the buffer halo DASHED —
	// using the same `aoi` spec as the Explore map, so the two are pixel-consistent.
	// Behaviour is prop-driven:
	//   - `loading`  → shows the overlay (e.g. while the preview is being fetched)
	//   - `animate`  → fly/ease to the bbox (default OFF: an instant fit)
	//   - `fit`      → padding / maxZoom / fly duration
	//
	// Anti-flicker: an opaque curtain covers the map until it has fully SETTLED at
	// the region (MapLibre `idle` = camera done + basemap tiles loaded), then the
	// curtain fades out — so the world→region jump and the tile pop-in are never
	// seen. A re-fetch shows a lighter blur instead, keeping the map visible.
	let {
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		animate = false,
		fit = {}
	}: {
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		animate?: boolean;
		fit?: { padding?: number; maxZoom?: number; duration?: number };
	} = $props();

	let container: HTMLDivElement;
	let map: MlMap | undefined = $state();
	let ready = $state(false);
	// `revealed` = the map has shown the region at least once → lift the curtain.
	let revealed = $state(false);
	let appliedBbox = false;
	let revealArmed = false;

	onMount(() => {
		let m: MlMap | undefined;
		import('maplibre-gl').then(({ Map }) => {
			m = new Map({ container, style: BASEMAP_STYLE_URL, center: [0, 20], zoom: 1 });
			map = m;
			m.on('load', () => (ready = true));
		});
		return () => m?.remove();
	});

	$effect(() => {
		if (!map || !ready) return;
		const fc = (g: GeoJSON.Geometry | null): GeoJSON.FeatureCollection => ({
			type: 'FeatureCollection',
			features: g ? [{ type: 'Feature', geometry: g, properties: {} }] : []
		});
		const regionData = fc(regionGeometry);
		const bufferData = fc(bufferGeometry);
		const rSrc = map.getSource('aoi-region');
		if (rSrc && 'setData' in rSrc) {
			(rSrc as GeoJSONSource).setData(regionData);
			(map.getSource('aoi-buffer') as GeoJSONSource).setData(bufferData);
		} else {
			map.addSource('aoi-region', { type: 'geojson', data: regionData });
			map.addSource('aoi-buffer', { type: 'geojson', data: bufferData });
			// Buffer (dashed) under the boundary; faint fill under the solid line.
			map.addLayer({
				id: 'aoi-buffer-line',
				type: 'line',
				source: 'aoi-buffer',
				paint: aoiBufferLinePaint()
			});
			map.addLayer({
				id: 'aoi-region-fill',
				type: 'fill',
				source: 'aoi-region',
				paint: aoiRegionFillPaint()
			});
			map.addLayer({
				id: 'aoi-region-line',
				type: 'line',
				source: 'aoi-region',
				paint: aoiRegionLinePaint()
			});
		}
		if (bbox) {
			map.fitBounds(
				[
					[bbox[0], bbox[1]],
					[bbox[2], bbox[3]]
				],
				{
					padding: fit.padding ?? 40,
					maxZoom: fit.maxZoom ?? 12,
					// Default: jump instantly (no fly). Opt in to the animation.
					animate,
					duration: animate ? (fit.duration ?? 600) : 0
				}
			);
			appliedBbox = true;
		}

		// Arm the reveal exactly once. Wait for the region fit to settle (`idle`)
		// so we never lift the curtain on the world view or mid-tile-load. If
		// loading finished without a bbox (e.g. an error), reveal anyway so the
		// curtain can't hang.
		if (!revealed && !revealArmed) {
			if (appliedBbox) {
				revealArmed = true;
				map.once('idle', () => (revealed = true));
			} else if (!loading) {
				revealArmed = true;
				revealed = true;
			}
		}
	});

	const curtainHidden = $derived(revealed && !loading);
</script>

<div class="relative h-full min-h-[420px] w-full">
	<div
		bind:this={container}
		class="border-border h-full w-full overflow-hidden rounded-lg border"
	></div>

	<!-- Curtain: opaque until the first region render settles; a light blur on
	     re-fetch; faded out (and click-through) once settled. -->
	<div
		class={cn(
			'absolute inset-0 flex items-center justify-center rounded-lg border transition-all duration-500',
			curtainHidden ? 'pointer-events-none opacity-0' : 'opacity-100',
			revealed && loading ? 'bg-background/50 backdrop-blur-sm' : 'bg-card'
		)}
		role="status"
		aria-live="polite"
		aria-hidden={curtainHidden}
	>
		{#if loading || !revealed}
			<span class="text-muted-foreground flex items-center gap-2 text-sm font-medium">
				<span class="h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent"
				></span>
				Loading map…
			</span>
		{/if}
	</div>
</div>
