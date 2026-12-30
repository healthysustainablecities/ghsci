<script lang="ts">
	import { QueryClientProvider, type QueryClient } from '@tanstack/svelte-query';
	import type { ComponentProps } from 'svelte';
	import MetricHeadline from '#lib/components/results/MetricHeadline.svelte';

	let { client, pill }: { client: QueryClient; pill: ComponentProps<typeof MetricHeadline> } =
		$props();
</script>

<QueryClientProvider {client}>
	<MetricHeadline {...pill} />
</QueryClientProvider>
