<script lang="ts">
	// Test-only wrapper shared by the source-editor suites: provides a
	// QueryClient context so an editor whose fields call useQueryClient can
	// render in isolation. Takes the editor as a prop — one harness instead
	// of a byte-identical copy per editor. Not a route (no `+` prefix).
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import type { Component } from 'svelte';

	// `props` forwards to the editor under test — an editor that takes callbacks
	// (rather than only reading the store) cannot be exercised without them.
	let {
		client,
		editor: Editor,
		props = {}
	}: { client: QueryClient; editor: Component; props?: Record<string, unknown> } = $props();
</script>

<QueryClientProvider {client}>
	<Editor {...props} />
</QueryClientProvider>
