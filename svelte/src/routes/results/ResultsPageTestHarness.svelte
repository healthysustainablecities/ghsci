<script lang="ts">
	// Test-only wrapper: provides a QueryClient context so the results +page (which
	// uses createQuery factories) can render in isolation. Not a route (no `+` prefix).
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import Page from './+page.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<Page />
</QueryClientProvider>
