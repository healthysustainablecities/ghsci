<script lang="ts">
	import type * as GeoJSON from 'geojson';
	import type { Map as MlMap } from 'maplibre-gl';
	import { Crosshair } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import MapPreview from '#lib/components/widgets/MapPreview.svelte';
	import RegionDrawControl from './RegionDrawControl.svelte';
	import type { RegionInput } from '#lib/api/queries.js';
	import { fitMapToBbox } from '#lib/components/map/mapCamera.js';
	import * as m from '#lib/paraglide/messages.js';

	// The region map: the shared AOI preview plus the controls only this screen
	// wants. `MapPreview` stays a plain depiction — the dashboard hero mounts it
	// non-interactive, and a draw toolbar there would be chrome that does nothing.
	let {
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		bufferM = 1600,
		ondrawn
	}: {
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		bufferM?: number;
		ondrawn: (region: RegionInput) => void;
	} = $props();

	let map = $state<MlMap | undefined>();
	// The user is looking at the shape they just drew; re-framing on its bbox pulls
	// the view out from under them. A timer would only DEFER that — the drawn bbox
	// stays an unfitted key, so the camera snaps the moment refitting resumes. This
	// latches on the geometry instead: the first boundary to arrive after a draw IS
	// the drawing, and the one after that came from somewhere else and frames
	// normally.
	let awaitingDrawn = $state(false);
	let holdFrame = $state(false);
	let lastGeometry: GeoJSON.Geometry | null = null;

	function onDrawn(region: RegionInput): void {
		awaitingDrawn = true;
		ondrawn(region);
	}

	$effect(() => {
		const geometry = regionGeometry;
		if (geometry === lastGeometry) return;
		lastGeometry = geometry ?? null;
		if (awaitingDrawn) {
			awaitingDrawn = false;
			holdFrame = true;
		} else {
			holdFrame = false;
		}
	});

	function fit(): void {
		if (map && bbox) fitMapToBbox(map, bbox, { padding: 40, maxZoom: 12 });
	}
</script>

<div class="relative h-full">
	<MapPreview bind:map {regionGeometry} {bufferGeometry} {bbox} {loading} refit={!holdFrame} />

	<!-- Themed to match the app's other in-map controls (BaseMap's fit/style
		 stack) rather than MapLibre's own, which ignores the theme. -->
	<div class="absolute top-3 left-3 z-10">
		<Button
			type="button"
			variant="secondary"
			size="icon-sm"
			aria-label={m.region_map_fit()}
			title={m.region_map_fit()}
			disabled={!map || !bbox}
			onclick={fit}
		>
			<Crosshair class="size-4" />
		</Button>
	</div>

	<RegionDrawControl {map} {bufferM} ondrawn={onDrawn} />
</div>
