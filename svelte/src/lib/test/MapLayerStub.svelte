<script lang="ts">
	// Test stub for a svelte-maplibre-gl source or layer: renders its id (and its
	// children, for a source) and the rest of its props as JSON, so a test can see
	// which layers a component declares and how, without MapLibre/WebGL.
	import type { Snippet } from 'svelte';
	let { id, children, ...props }: { id: string; children?: Snippet } = $props();
</script>

<div data-testid="map-layer" data-layer={id} data-props={JSON.stringify(props)}>
	{@render children?.()}
</div>
