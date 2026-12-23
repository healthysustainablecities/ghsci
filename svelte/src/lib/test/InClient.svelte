<script lang="ts">
	// Test-only: runs `setup` at component init under a query client, for a controller
	// that needs both.
	import { setQueryClientContext, type QueryClient } from '@tanstack/svelte-query';
	import { untrack } from 'svelte';

	let { client, setup }: { client: QueryClient; setup: () => void } = $props();
	untrack(() => {
		setQueryClientContext(client);
		setup();
	});
</script>
