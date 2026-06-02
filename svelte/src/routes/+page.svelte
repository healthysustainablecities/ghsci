<script lang="ts">
	import { onMount } from 'svelte';
	import { api } from '$lib/api/client';
	import { Button } from '$lib/components/ui/button';

	let status = $state<'loading' | 'ok' | 'error'>('loading');

	onMount(async () => {
		const { data, error } = await api.GET('/api/v1/catalog/enums');
		status = error || !data ? 'error' : 'ok';
	});
</script>

<svelte:head><title>GHSCI</title></svelte:head>

<main class="mx-auto max-w-2xl px-6 py-20">
	<h1 class="text-4xl font-bold tracking-tight">GHSCI</h1>
	<p class="text-muted-foreground mt-2">Global Healthy &amp; Sustainable City Indicators</p>

	<div class="mt-8 flex items-center gap-4">
		<Button href="/settings/region">Define a region →</Button>
		<span class="text-muted-foreground text-sm">
			{#if status === 'loading'}Checking API…{:else if status === 'ok'}● API connected{:else}● API
				unreachable{/if}
		</span>
	</div>
</main>
