<script lang="ts">
	// Test stub for ResultsMap — no MapLibre/WebGL. Exposes the few props the
	// keep-previous/dim behaviour test asserts (the PAINTED metric label and whether it's
	// dimmed) as data attributes; any other props are accepted + ignored.
	import type { ValueColumns, ValueSummary } from '#lib/api/valuesTransport.js';

	let {
		pending = false,
		metricLabel = '',
		grain = '',
		columns = null,
		regionLoading = false,
		visible = true,
		paintUnavailable = false,
		zoomRequest = null
	}: {
		pending?: boolean;
		metricLabel?: string;
		grain?: string;
		columns?: ValueColumns | ValueSummary | null;
		regionLoading?: boolean;
		visible?: boolean;
		paintUnavailable?: boolean;
		zoomRequest?: { zoom: number } | null;
	} = $props();
</script>

<div
	data-testid="results-map"
	data-pending={pending ? 'true' : 'false'}
	data-metric-label={metricLabel}
	data-grain={grain}
	data-value-count={columns?.finiteCount ?? 0}
	data-region-loading={regionLoading ? 'true' : 'false'}
	data-visible={visible ? 'true' : 'false'}
	data-paint-unavailable={paintUnavailable ? 'true' : 'false'}
	data-zoom-request={zoomRequest?.zoom ?? ''}
></div>
