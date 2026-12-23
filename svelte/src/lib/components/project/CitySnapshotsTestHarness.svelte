<script lang="ts">
	// Test-only wrapper: the QueryClient context the card reads its list through.
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import CitySnapshots from './CitySnapshots.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<CitySnapshots projectId="p1" />
</QueryClientProvider>
