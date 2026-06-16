<script lang="ts">
	// Test-only wrapper: provides a QueryClient context so the explore +page (which
	// calls useQueryClient()) can render in isolation. Not a route (no `+` prefix).
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import { topbar } from '$lib/stores/topbar.svelte';
	import Page from './+page.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<!-- Minimal stand-in for the app top bar's action slot (the real bar lives in
		 the root layout) so the page's registered action button renders here. -->
	<div>{@render topbar.current?.()}</div>
	<Page />
</QueryClientProvider>
