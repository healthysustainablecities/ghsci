<script lang="ts">
	// Test-only wrapper: UsersPanel reads TanStack Query context now that the
	// admin surface rides the query layer (same pattern as AppTopBarHarness).
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import UsersPanel from './UsersPanel.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<UsersPanel />
</QueryClientProvider>
