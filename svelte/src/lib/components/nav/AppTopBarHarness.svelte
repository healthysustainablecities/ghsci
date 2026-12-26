<script lang="ts">
	// Test-only wrapper: AppTopBar reads TanStack Query context, and the run its
	// project's layout owns.
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import RunHost from '#lib/workflow/RunHost.svelte';
	import AppTopBar from './AppTopBar.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	{#if projectStore.id}<RunHost projectId={projectStore.id} />{/if}
	<AppTopBar />
</QueryClientProvider>
