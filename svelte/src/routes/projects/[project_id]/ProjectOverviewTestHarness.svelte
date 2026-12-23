<script lang="ts">
	// Test-only wrapper: the Overview reads several project-scoped queries, so it
	// needs a QueryClient context. Not a route.
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import AfterPhases from '#lib/test/AfterPhases.svelte';
	import Overview from './+page.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<AfterPhases />
	<Overview />
</QueryClientProvider>
