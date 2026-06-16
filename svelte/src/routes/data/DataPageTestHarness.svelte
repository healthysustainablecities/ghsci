<script lang="ts">
	// Test-only wrapper: provides a QueryClient context so the data +page can
	// render in isolation. Not a route.
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import Page from './+page.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<Page />
</QueryClientProvider>
