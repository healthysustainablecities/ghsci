<script lang="ts">
	// Test stub for ResultsMap — no MapLibre/WebGL. Exposes what the page tests assert
	// (the PAINTED frame, what it waits for, the frame staged behind it) as data
	// attributes, and a button per staged raster that reports its tiles in, as the real map
	// does; like it, it reports by itself one whose TileJSON cannot be read.
	// It renders the map's extra controls (the layers control), as the real
	// control group does. Any other props are accepted + ignored.
	import type { Snippet } from 'svelte';
	import { useRasterTileJson } from '#lib/api/layers.js';
	import type { PaintFrame } from '#lib/analysis/resultsController.svelte.js';

	let {
		waiting = null,
		metricLabel = '',
		grain = '',
		frame = null,
		staged = null,
		onTilesReady,
		regionLoading = false,
		visible = true,
		layerOpacity = 1,
		controls
	}: {
		waiting?: string | null;
		metricLabel?: string;
		grain?: string;
		frame?: PaintFrame | null;
		staged?: PaintFrame | null;
		onTilesReady?: (url: string) => void;
		regionLoading?: boolean;
		visible?: boolean;
		layerOpacity?: number;
		controls?: Snippet;
	} = $props();

	for (const url of [() => staged?.rasterUrl ?? null, () => staged?.noneUrl ?? null]) {
		const tileJson = useRasterTileJson(url);
		$effect(() => {
			const address = url();
			if (address && tileJson.failed) onTilesReady?.(address);
		});
	}
</script>

<div
	data-testid="results-map"
	data-waiting={waiting ?? ''}
	data-metric-label={metricLabel}
	data-grain={grain}
	data-raster-url={frame?.rasterUrl ?? ''}
	data-none-url={frame?.noneUrl ?? ''}
	data-transparent-below={frame?.transparentBelow ?? ''}
	data-region-loading={regionLoading ? 'true' : 'false'}
	data-colors={frame?.scale.colors.join() ?? ''}
	data-staged-url={staged?.rasterUrl ?? ''}
	data-staged-none-url={staged?.noneUrl ?? ''}
	data-staged-colors={staged?.scale.colors.join() ?? ''}
	data-staged-ends={staged ? `${staged.scale.min} ${staged.scale.max}` : ''}
	data-visible={visible ? 'true' : 'false'}
	data-opacity={layerOpacity}
>
	{@render controls?.()}
	<button type="button" onclick={() => staged?.rasterUrl && onTilesReady?.(staged.rasterUrl)}>
		staged tiles loaded
	</button>
	<button type="button" onclick={() => staged?.noneUrl && onTilesReady?.(staged.noneUrl)}>
		staged no-result squares loaded
	</button>
</div>
