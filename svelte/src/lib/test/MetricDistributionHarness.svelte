<script lang="ts">
	import { QueryClientProvider, type QueryClient } from '@tanstack/svelte-query';
	import type { ComponentProps } from 'svelte';
	import MetricDistribution from '#lib/components/results/MetricDistribution.svelte';

	let {
		client,
		widget
	}: { client: QueryClient; widget: ComponentProps<typeof MetricDistribution> } = $props();
</script>

<QueryClientProvider {client}>
	<MetricDistribution {...widget} />
</QueryClientProvider>
