<script lang="ts">
	// Test stub for a svelte-maplibre-gl source or layer: renders its id (and its
	// children, for a source) so a test can see which layers a component declares,
	// without MapLibre/WebGL.
	import type { Snippet } from 'svelte';
	let { id, children }: { id: string; children?: Snippet } = $props();
</script>

<div data-testid="map-layer" data-layer={id}>{@render children?.()}</div>
