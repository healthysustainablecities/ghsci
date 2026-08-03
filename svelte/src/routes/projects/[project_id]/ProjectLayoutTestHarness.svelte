<script lang="ts">
	// Test-only wrapper: the project layout needs a QueryClient context (it reads the
	// cached project list to seed identity). Not a route.
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import Layout from './+layout.svelte';
	import SeedProbe from './SeedProbe.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<Layout><SeedProbe /></Layout>
</QueryClientProvider>
