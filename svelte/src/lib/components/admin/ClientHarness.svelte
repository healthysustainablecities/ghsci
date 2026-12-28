<script lang="ts">
	// Test-only: draws a component that reads the TanStack Query context.
	import { QueryClientProvider, type QueryClient } from '@tanstack/svelte-query';
	import type { Component } from 'svelte';

	let {
		client,
		component,
		...props
	}: { client: QueryClient; component: Component<never>; userId?: string } = $props();
	const Drawn = $derived(component as Component<{ userId?: string }>);
</script>

<QueryClientProvider {client}>
	<Drawn {...props} />
</QueryClientProvider>
