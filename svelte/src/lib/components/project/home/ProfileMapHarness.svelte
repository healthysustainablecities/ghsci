<script lang="ts">
	// Test seam: ProfileMap in a query client, its props its own, so that `rerender`
	// can change one (it unwraps a prop called `props`, which EditorQueryHarness takes).
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import type { ComponentProps } from 'svelte';
	import { mapStage } from '#lib/components/map/mapStage.svelte.js';
	import ProfileMap from './ProfileMap.svelte';

	let props: ComponentProps<typeof ProfileMap> = $props();
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
</script>

<QueryClientProvider {client}>
	<ProfileMap {...props} />
	<mapStage.component />
</QueryClientProvider>
