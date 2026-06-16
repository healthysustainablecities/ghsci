<script lang="ts">
	// Test-only wrapper: a QueryClient context around AppTopBar, with a sample
	// page-action snippet registered so the bar's action slot has something to show.
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import { topbar } from '$lib/stores/topbar.svelte';
	import AppTopBar from './AppTopBar.svelte';

	let { client }: { client: QueryClient } = $props();

	$effect(() => {
		topbar.set(sampleAction);
		return () => topbar.clear();
	});
</script>

{#snippet sampleAction()}
	<button type="button">Compute</button>
{/snippet}

<QueryClientProvider {client}>
	<AppTopBar />
</QueryClientProvider>
