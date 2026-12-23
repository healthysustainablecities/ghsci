<script lang="ts">
	// Test-only wrapper: provides a QueryClient context so the results +page (which
	// uses createQuery factories) can render in isolation, and stands in for the
	// app top bar's run chip, which reads the source the page registers (on a wide
	// screen; on a phone the page's own map pill carries it). Not a route.
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import { MediaQuery } from 'svelte/reactivity';
	import AfterPhases from '#lib/test/AfterPhases.svelte';
	import RunStatusChip from '#lib/components/workflow/RunStatusChip.svelte';
	import { runStatusSource } from '#lib/workflow/runStatusSource.svelte.js';
	import { WIDE_SCREEN } from '#lib/utils.js';
	import Page from './+page.svelte';

	let { client }: { client: QueryClient } = $props();
	const wide = new MediaQuery(WIDE_SCREEN, true);
</script>

<QueryClientProvider {client}>
	<AfterPhases />
	{#if wide.current && runStatusSource.current}
		<div data-testid="top-bar-chip"><RunStatusChip source={runStatusSource.current} /></div>
	{/if}
	<div class="relative h-[600px]" data-testid="analysis-page"><Page /></div>
</QueryClientProvider>
