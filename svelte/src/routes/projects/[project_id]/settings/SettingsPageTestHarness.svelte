<script lang="ts">
	// Test-only: one Settings page inside the real Settings layout, with a query
	// client, as the app shows it. Not a route (no `+` prefix).
	import { QueryClient, QueryClientProvider } from '@tanstack/svelte-query';
	import type { Component } from 'svelte';
	import SettingsLayout from './+layout.svelte';

	let { page: Page, client }: { page: Component; client: QueryClient } = $props();
</script>

<QueryClientProvider {client}>
	<SettingsLayout>
		<div data-testid="settings-page"><Page /></div>
	</SettingsLayout>
</QueryClientProvider>
