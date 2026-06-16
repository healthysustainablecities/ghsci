<script lang="ts">
	// Test-only wrapper: provides a QueryClient context so GtfsSourceEditor's
	// FileUploadField (which calls useQueryClient via uploadProfilesQuery) can
	// render in isolation. Not a route (no `+` prefix).
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import GtfsSourceEditor from './GtfsSourceEditor.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<GtfsSourceEditor />
</QueryClientProvider>
