<script lang="ts">
	// Test stub for ResultsMap — no MapLibre/WebGL. Exposes what the page tests assert
	// (the PAINTED frame, whether it's dimmed, the frame staged behind it) as data
	// attributes, and two buttons that stand in for what the real map reports: the
	// staged tiles are in, or the committed ones cannot be served yet. Any other props
	// are accepted + ignored.
	import type { PaintFrame } from '#lib/analysis/resultsController.svelte.js';

	let {
		pending = false,
		metricLabel = '',
		grain = '',
		frame = null,
		staged = null,
		onTilesReady,
		onUnavailable,
		regionLoading = false,
		visible = true
	}: {
		pending?: boolean;
		metricLabel?: string;
		grain?: string;
		frame?: PaintFrame | null;
		staged?: PaintFrame | null;
		onTilesReady?: (url: string) => void;
		onUnavailable?: (unavailable: boolean) => void;
		regionLoading?: boolean;
		visible?: boolean;
	} = $props();
</script>

<div
	data-testid="results-map"
	data-pending={pending ? 'true' : 'false'}
	data-metric-label={metricLabel}
	data-grain={grain}
	data-attribute={frame?.attribute ?? ''}
	data-tiles={frame?.tiles[0] ?? ''}
	data-staged-tiles={staged?.tiles[0] ?? ''}
	data-region-loading={regionLoading ? 'true' : 'false'}
	data-visible={visible ? 'true' : 'false'}
>
	<button type="button" onclick={() => staged && onTilesReady?.(staged.tiles[0])}>
		staged tiles loaded
	</button>
	<button type="button" onclick={() => onUnavailable?.(true)}>tiles unavailable</button>
	<button type="button" onclick={() => onUnavailable?.(false)}>tiles available</button>
</div>
