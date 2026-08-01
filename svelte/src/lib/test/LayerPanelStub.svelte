<!-- ponytail: UNUSED as of 2026-08-01 — the test that stubbed LayerPanel no longer
	 does. Kept as the pattern for stubbing a map-dependent component in browser tests. -->
<script lang="ts">
	// Test stub for LayerPanel — renders a marker only; accepts (ignores) any props.
	const props = $props();
</script>

<div
	data-testid="layer-panel"
	data-layers={((props as { layers?: unknown[] }).layers ?? []).length}
></div>
