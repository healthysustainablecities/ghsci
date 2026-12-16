<script lang="ts">
	// Test stub for ResultsMap — no MapLibre/WebGL. Exposes what the page tests assert
	// (the PAINTED frame, whether it's dimmed, the frame staged behind it) as data
	// attributes, and a button that reports the staged tiles in, as the real map does.
	// Any other props are accepted + ignored.
	import type { PaintFrame } from '#lib/analysis/resultsController.svelte.js';

	let {
		pending = false,
		metricLabel = '',
		grain = '',
		frame = null,
		staged = null,
		onTilesReady,
		regionLoading = false,
		visible = true
	}: {
		pending?: boolean;
		metricLabel?: string;
		grain?: string;
		frame?: PaintFrame | null;
		staged?: PaintFrame | null;
		onTilesReady?: (url: string) => void;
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
	data-staged-url={staged?.rasterUrl ?? ''}
	data-visible={visible ? 'true' : 'false'}
>
	<button type="button" onclick={() => staged?.rasterUrl && onTilesReady?.(staged.rasterUrl)}>
		staged tiles loaded
	</button>
</div>
