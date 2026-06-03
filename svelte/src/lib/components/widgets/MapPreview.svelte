<script lang="ts">
	import { onMount } from 'svelte';
	import 'maplibre-gl/dist/maplibre-gl.css';
	import type { GeoJSONSource, Map as MlMap, StyleSpecification } from 'maplibre-gl';
	import { cn } from '$lib/utils';

	// Reusable map preview: draws a GeoJSON geometry on a key-free OSM basemap and
	// fits to its bbox. Not region-specific — any geo config can use it. Behaviour
	// is prop-driven so the component is reusable:
	//   - `loading`  → shows the overlay (e.g. while the data is being fetched)
	//   - `animate`  → fly/ease to the bbox (default OFF: an instant fit)
	//   - `fit`      → padding / maxZoom / fly duration
	//   - `fillColor` / `lineColor` → styling
	//
	// Anti-flicker: an opaque curtain covers the map until it has fully SETTLED at
	// the region (MapLibre `idle` = camera done + basemap tiles loaded), then the
	// curtain fades out — so the world→region jump and the tile pop-in are never
	// seen. A re-fetch shows a lighter blur instead, keeping the map visible.
	let {
		geometry = null,
		bbox = null,
		loading = false,
		animate = false,
		fit = {},
		fillColor = '#6366f1',
		lineColor = '#6366f1'
	}: {
		geometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		animate?: boolean;
		fit?: { padding?: number; maxZoom?: number; duration?: number };
		fillColor?: string;
		lineColor?: string;
	} = $props();

	let container: HTMLDivElement;
	let map: MlMap | undefined = $state();
	let ready = $state(false);
	// `revealed` = the map has shown the region at least once → lift the curtain.
	let revealed = $state(false);
	let appliedBbox = false;
	let revealArmed = false;

	const STYLE: StyleSpecification = {
		version: 8,
		sources: {
			osm: {
				type: 'raster',
				tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
				tileSize: 256,
				attribution: '© OpenStreetMap contributors'
			}
		},
		layers: [{ id: 'osm', type: 'raster', source: 'osm' }]
	};

	onMount(() => {
		let m: MlMap | undefined;
		import('maplibre-gl').then(({ Map }) => {
			m = new Map({ container, style: STYLE, center: [0, 20], zoom: 1 });
			map = m;
			m.on('load', () => (ready = true));
		});
		return () => m?.remove();
	});

	$effect(() => {
		if (!map || !ready) return;
		const data: GeoJSON.FeatureCollection = {
			type: 'FeatureCollection',
			features: geometry ? [{ type: 'Feature', geometry, properties: {} }] : []
		};
		const src = map.getSource('region');
		if (src && 'setData' in src) {
			(src as GeoJSONSource).setData(data);
		} else {
			map.addSource('region', { type: 'geojson', data });
			map.addLayer({
				id: 'region-fill',
				type: 'fill',
				source: 'region',
				paint: { 'fill-color': fillColor, 'fill-opacity': 0.25 }
			});
			map.addLayer({
				id: 'region-line',
				type: 'line',
				source: 'region',
				paint: { 'line-color': lineColor, 'line-width': 2 }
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
