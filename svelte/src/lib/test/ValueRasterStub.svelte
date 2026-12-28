<script lang="ts">
	// Test stub for ValueRasterLayer: no tiles and no TileJSON, only its props. A click
	// says its tiles are in; `layer` on the element is its props, functions included.
	let props: Record<string, unknown> & { url?: string; onReady?: (url: string) => void } = $props();
</script>

<button
	type="button"
	aria-label="raster"
	data-testid="value-raster"
	data-props={JSON.stringify(props)}
	onclick={() => props.onReady?.(props.url!)}
	{@attach (element) => void Object.assign(element, { layer: props })}
></button>
