<script lang="ts">
	// Test stub for LayerMap — no MapLibre/WebGL. Accepts (and ignores) any props.
	const props = $props();
</script>

<div
	data-testid="layer-map"
	data-layers={((props as { layers?: unknown[] }).layers ?? []).length}
></div>
