<script lang="ts">
	// Test stub for RegionMap: no MapLibre, and a button that draws.
	let { ondrawn }: { ondrawn?: (region: unknown) => void } = $props();
</script>

<button
	onclick={() => ondrawn?.({ kind: 'geojson', geojson: { type: 'Polygon', coordinates: [] } })}
>
	draw
</button>
