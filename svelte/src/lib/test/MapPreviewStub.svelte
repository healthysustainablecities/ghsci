<script lang="ts">
	// Test stub for MapPreview — renders nothing (no MapLibre/WebGL) but accepts
	// the same props so mocking it in component tests is warning-free.
	let {
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		interactive = true,
		fit = undefined,
		refit = true,
		draw = null,
		points = null,
		areas = null,
		class: className = ''
	}: {
		regionGeometry?: unknown;
		bufferGeometry?: unknown;
		bbox?: unknown;
		loading?: boolean;
		interactive?: boolean;
		fit?: unknown;
		refit?: boolean;
		draw?: unknown;
		points?: { features: unknown[] } | null;
		areas?: { areas: { features: unknown[] } } | null;
		class?: string;
	} = $props();
</script>

<div
	data-testid="map-stub"
	data-state={`${loading}-${regionGeometry != null}-${bufferGeometry != null}-${bbox != null}`}
	data-region={regionGeometry ? JSON.stringify(regionGeometry) : ''}
	data-interactive={interactive}
	data-fit={fit ? JSON.stringify(fit) : ''}
	data-refit={refit}
	data-draw={draw != null}
	data-points={points?.features.length ?? ''}
	data-areas={areas?.areas.features.length ?? ''}
	class={className}
></div>
