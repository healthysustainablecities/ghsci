<script lang="ts">
	// Test stub for ResultsMap — no MapLibre/WebGL. Exposes the few props the
	// keep-previous/dim behaviour test asserts (the PAINTED metric label and whether it's
	// dimmed) as data attributes; any other props are accepted + ignored.
	let {
		pending = false,
		metricLabel = '',
		grain = '',
		valueById = {},
		regionLoading = false,
		visible = true
	}: {
		pending?: boolean;
		metricLabel?: string;
		grain?: string;
		valueById?: Record<string, number>;
		regionLoading?: boolean;
		visible?: boolean;
	} = $props();
</script>

<div
	data-testid="results-map"
	data-pending={pending ? 'true' : 'false'}
	data-metric-label={metricLabel}
	data-grain={grain}
	data-value-count={Object.keys(valueById).length}
	data-region-loading={regionLoading ? 'true' : 'false'}
	data-visible={visible ? 'true' : 'false'}
></div>
