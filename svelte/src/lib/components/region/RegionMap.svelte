<script lang="ts">
	import type * as GeoJSON from 'geojson';
	import MapPreview from '#lib/components/widgets/MapPreview.svelte';
	import type { RegionInput } from '#lib/api/queries.js';
	import { DEFAULT_REGION_BUFFER_M } from '#lib/stores/project/defaults.js';

	// The region map: the shared study-area map with the draw tool on it. The
	// dashboard hero mounts the same map without one.
	let {
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		bufferM = DEFAULT_REGION_BUFFER_M,
		ondrawn
	}: {
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		bufferM?: number;
		ondrawn: (region: RegionInput) => void;
	} = $props();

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
</script>

<div class="relative h-full">
	<MapPreview
		{regionGeometry}
		{bufferGeometry}
		{bbox}
		{loading}
		refit={!holdFrame}
		draw={{ bufferM, ondrawn: onDrawn }}
	/>
</div>
