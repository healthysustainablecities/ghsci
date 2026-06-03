<script lang="ts">
	import '../app.css';
	import type { Snippet } from 'svelte';
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';

	let { children }: { children: Snippet } = $props();

	// Created in component scope (NOT a module singleton) so SSR doesn't share a
	// cache across requests. Client-side it's created once for the app shell.
	// Queries are gated to the browser in lib/api/queries.ts, so nothing fetches
	// during SSR. Cross-reload persistence is handled server-side by the file
	// cache, so the client cache stays in-memory by design.
	const queryClient = new QueryClient({
		defaultOptions: {
			queries: {
				staleTime: 30_000,
				gcTime: 5 * 60_000,
				refetchOnWindowFocus: false,
				retry: 1
			}
		}
	});
</script>

<QueryClientProvider client={queryClient}>
	{@render children()}
</QueryClientProvider>
