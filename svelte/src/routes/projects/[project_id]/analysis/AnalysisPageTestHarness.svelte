<script lang="ts">
	// Test-only wrapper: provides a QueryClient context so the results +page (which
	// uses createQuery factories) can render in isolation, and stands in for the
	// layouts around it: the run's owner, its status and its panel. Not a route.
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import AfterPhases from '#lib/test/AfterPhases.svelte';
	import RunPanel from '#lib/components/workflow/RunPanel.svelte';
	import RunStatusControl from '#lib/components/workflow/RunStatusControl.svelte';
	import RunHost from '#lib/workflow/RunHost.svelte';
	import { currentRun } from '#lib/workflow/currentRun.svelte.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import Page from './+page.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<AfterPhases />
	<RunHost projectId={projectStore.id} />
	{#if currentRun.current}
		<div data-testid="top-bar-run"><RunStatusControl run={currentRun.current} commands /></div>
	{/if}
	<div class="relative h-[600px]" data-testid="analysis-page">
		<Page />
		{#if currentRun.current && currentRun.panelOpen}<RunPanel run={currentRun.current} />{/if}
	</div>
</QueryClientProvider>
