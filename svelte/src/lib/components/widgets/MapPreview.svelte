<script lang="ts">
	import {
		aoiBufferLinePaint,
		aoiRegionFillPaint,
		aoiRegionLinePaint
	} from '$lib/components/map/aoi';
	import { BASEMAP_CONFIG } from '$lib/components/map/basemap';
	import { MapCamera } from '$lib/components/map/mapCamera.svelte';
	import { Spinner } from '$lib/components/ui/spinner';
	import { cn } from '$lib/utils';
	import type * as GeoJSON from 'geojson';
	import type { GeoJSONSource, Map as MlMap } from 'maplibre-gl';
	import { onMount } from 'svelte';

	// AOI map preview: draws the project region on the shared basemap as the
	// canonical AOI depiction — the real boundary SOLID, the buffer halo DASHED —
	// using the same `aoi` spec as the Explore map, so the two are pixel-consistent.
	// Behaviour is prop-driven:
	//   - `loading`  → shows the overlay (e.g. while the preview is being fetched)
	//   - `animate`  → fly/ease to the bbox (default OFF: an instant fit)
	//   - `fit`      → padding / maxZoom / fly duration
	//   - `interactive` → allow or disable user gestures (default ON)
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
		fit = {},
		interactive = true,
		attribution = 'default',
		class: className
	}: {
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		animate?: boolean;
		fit?: { padding?: number; maxZoom?: number; duration?: number };
		interactive?: boolean;
		attribution?: 'default' | 'compact' | 'hidden';
		class?: string;
	} = $props();

	let container: HTMLDivElement;
	let map: MlMap | undefined = $state();
	let ready = $state(false);
	// One-shot framing + reveal-on-settle, shared with the declarative map shells.
	const camera = new MapCamera();

	onMount(() => {
		let m: MlMap | undefined;
		let cancelled = false;
		import('maplibre-gl').then(({ AttributionControl, Map }) => {
			if (cancelled || !container) return;
			m = new Map({
				container,
				style: BASEMAP_CONFIG.styleUrl,
				center: BASEMAP_CONFIG.initialCenter,
				zoom: BASEMAP_CONFIG.initialZoom,
				interactive,
				attributionControl: attribution === 'default' ? undefined : false
			});
			if (attribution === 'compact') {
				m.addControl(new AttributionControl({ compact: true }), 'bottom-right');
			}
			map = m;
			m.on('load', () => (ready = true));
		});
		return () => {
			cancelled = true;
			m?.remove();
		};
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
		camera.sync(map, bbox, 'preview', {
			loading,
			fit: {
				padding: fit.padding ?? 40,
				maxZoom: fit.maxZoom ?? 12,
				// Default: jump instantly (no fly). Opt in to the animation.
				animate,
				duration: animate ? (fit.duration ?? 600) : 0
			}
		});
	});

	const curtainHidden = $derived(camera.revealed && !loading);
</script>

<div class={cn('relative h-full min-h-[420px] w-full', className)}>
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
			camera.revealed && loading ? 'bg-background/50 backdrop-blur-sm' : 'bg-card'
		)}
		role="status"
		aria-live="polite"
		aria-hidden={curtainHidden}
	>
		{#if loading || !camera.revealed}
			<span class="text-muted-foreground flex items-center gap-2 text-sm font-medium">
				<Spinner class="size-4" aria-hidden="true" />
				Loading…
			</span>
		{/if}
	</div>
</div>
