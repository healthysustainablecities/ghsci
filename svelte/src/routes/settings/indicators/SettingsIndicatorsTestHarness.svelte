<script lang="ts">
	// Test-only wrapper: provides a QueryClient context so the settings indicators
	// +page (which loads the catalog via createQuery) can render in isolation.
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import Page from './+page.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<Page />
</QueryClientProvider>
