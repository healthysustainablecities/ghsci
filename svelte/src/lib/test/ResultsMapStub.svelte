<script lang="ts">
	// Test stub for ResultsMap — no MapLibre/WebGL. Accepts (and ignores) any props.
	const props = $props();
</script>

<div data-testid="results-map" data-attr={(props as { attr?: string }).attr ?? ''}></div>
