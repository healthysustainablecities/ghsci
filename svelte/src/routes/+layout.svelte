<script lang="ts">
	import '../app.css';
	import type { Snippet } from 'svelte';
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import AppTopBar from '$lib/components/nav/AppTopBar.svelte';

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
	<!-- App shell: a fixed top bar over a single scroll/fill region. The content
		 wrapper is `flex-1 min-h-0 overflow-auto` so full-viewport map pages (root
		 `h-full`) fill exactly with no page scroll, while tall pages scroll inside
		 it — the bar stays pinned either way (the `min-h-0` is load-bearing). -->
	<div class="flex h-screen flex-col">
		<AppTopBar />
		<div class="min-h-0 flex-1 overflow-auto">
			{@render children()}
		</div>
	</div>
</QueryClientProvider>
