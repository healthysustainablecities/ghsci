<script lang="ts">
	// Test stub for MapPreview — renders nothing (no MapLibre/WebGL) but accepts
	// the same props so mocking it in component tests is warning-free.
	let {
		geometry = null,
		bbox = null,
		loading = false
	}: {
		geometry?: unknown;
		bbox?: unknown;
		loading?: boolean;
	} = $props();
</script>

<div data-testid="map-stub" data-state={`${loading}-${geometry != null}-${bbox != null}`}></div>
