<script lang="ts">
	// Test-only wrapper: provides a QueryClient context so OsmSourceEditor's
	// FileUploadField (which calls useQueryClient via uploadProfilesQuery) can
	// render in isolation. Not a route (no `+` prefix).
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import OsmSourceEditor from './OsmSourceEditor.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<OsmSourceEditor />
</QueryClientProvider>
