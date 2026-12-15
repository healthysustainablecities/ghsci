<script lang="ts">
	// Test stub for ResultsMap — no MapLibre/WebGL. Exposes what the page tests assert
	// (the PAINTED frame and whether it's dimmed) as data attributes. Any other props
	// are accepted + ignored.
	import type { PaintFrame } from '#lib/analysis/resultsController.svelte.js';

	let {
		pending = false,
		metricLabel = '',
		grain = '',
		frame = null,
		regionLoading = false,
		visible = true
	}: {
		pending?: boolean;
		metricLabel?: string;
		grain?: string;
		frame?: PaintFrame | null;
		regionLoading?: boolean;
		visible?: boolean;
	} = $props();
</script>

<div
	data-testid="results-map"
	data-pending={pending ? 'true' : 'false'}
	data-metric-label={metricLabel}
	data-grain={grain}
	data-raster-url={frame?.rasterUrl ?? ''}
	data-transparent-below={frame?.transparentBelow ?? ''}
	data-region-loading={regionLoading ? 'true' : 'false'}
	data-visible={visible ? 'true' : 'false'}
></div>
