<script lang="ts">
	// Test stub for MapPreview — renders nothing (no MapLibre/WebGL) but accepts
	// the same props so mocking it in component tests is warning-free.
	let {
		map = $bindable(),
		geometry = null,
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		attribution = 'default',
		interactive = true,
		fit = undefined,
		refit = true,
		class: className = ''
	}: {
		map?: unknown;
		geometry?: unknown;
		regionGeometry?: unknown;
		bufferGeometry?: unknown;
		bbox?: unknown;
		loading?: boolean;
		attribution?: string;
		interactive?: boolean;
		fit?: unknown;
		refit?: boolean;
		class?: string;
	} = $props();
</script>

<div
	data-testid="map-stub"
	data-state={`${loading}-${(geometry ?? regionGeometry) != null}-${bufferGeometry != null}-${bbox != null}`}
	data-attribution={attribution}
	data-interactive={interactive}
	data-fit={fit ? JSON.stringify(fit) : ''}
	data-refit={refit}
	class={className}
></div>
