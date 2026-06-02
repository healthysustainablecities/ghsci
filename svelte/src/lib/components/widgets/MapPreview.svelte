<script lang="ts">
	import { onMount } from 'svelte';
	import 'maplibre-gl/dist/maplibre-gl.css';
	import type { GeoJSONSource, Map as MlMap, StyleSpecification } from 'maplibre-gl';

	// Reusable map preview: draws a GeoJSON geometry on a key-free OSM basemap and
	// fits to its bbox. Not region-specific — any geo config can use it.
	let {
		geometry = null,
		bbox = null
	}: {
		geometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
	} = $props();

	let container: HTMLDivElement;
	let map: MlMap | undefined = $state();
	let ready = $state(false);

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
				paint: { 'fill-color': '#6366f1', 'fill-opacity': 0.25 }
			});
			map.addLayer({
				id: 'region-line',
				type: 'line',
				source: 'region',
				paint: { 'line-color': '#6366f1', 'line-width': 2 }
			});
		}
		if (bbox) {
			map.fitBounds(
				[
					[bbox[0], bbox[1]],
					[bbox[2], bbox[3]]
				],
				{ padding: 40, duration: 600, maxZoom: 12 }
			);
		}
	});
</script>

<div
	bind:this={container}
	class="border-border h-full min-h-[420px] w-full overflow-hidden rounded-lg border"
></div>
