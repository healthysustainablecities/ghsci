<script lang="ts">
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import SystemMaintenancePanel from './SystemMaintenancePanel.svelte';

	let { client }: { client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<SystemMaintenancePanel />
</QueryClientProvider>
