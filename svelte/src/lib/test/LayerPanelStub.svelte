<script lang="ts">
	// Test stub for LayerPanel — renders a marker only; accepts (ignores) any props.
	const props = $props();
</script>

<div
	data-testid="layer-panel"
	data-layers={((props as { layers?: unknown[] }).layers ?? []).length}
></div>
