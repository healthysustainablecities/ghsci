<script lang="ts">
	// Test-only wrapper: AppTopBar reads TanStack Query context.
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import AppTopBar from './AppTopBar.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<AppTopBar />
</QueryClientProvider>
