<script lang="ts">
	// Test stub for LayerMap — no MapLibre/WebGL. Accepts (and ignores) any props.
	const props = $props();
</script>

<div
	data-testid="layer-map"
	data-project={(props as { projectId?: string }).projectId}
	data-version={(props as { version?: string | null }).version ?? ''}
	data-layers={((props as { layers?: unknown[] }).layers ?? []).length}
></div>
