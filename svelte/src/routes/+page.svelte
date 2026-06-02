<!--
  Walking-skeleton landing page. Proves the full thread end-to-end:
  browser → (this server's /api proxy, or the vite dev proxy) → FastAPI → render,
  via the generated typed client. Replaced as real capability slices land.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { api } from '$lib/api/client';

	let status = $state<'loading' | 'ok' | 'error'>('loading');
	let groups = $state<{ name: string; count: number }[]>([]);
	let detail = $state('');

	async function loadEnums() {
		const { data, error } = await api.GET('/api/v1/catalog/enums');
		if (error || !data) {
			status = 'error';
			detail = typeof error === 'string' ? error : JSON.stringify(error ?? 'no data');
			return;
		}
		groups = Object.entries(data as Record<string, unknown>).map(([name, value]) => ({
			name,
			count: Array.isArray(value) ? value.length : 1
		}));
		status = 'ok';
	}

	onMount(loadEnums);
</script>

<svelte:head>
	<title>GHSCI</title>
</svelte:head>

<main>
	<h1>GHSCI</h1>
	<p class="lede">Global Healthy &amp; Sustainable City Indicators</p>

	<section class="card">
		{#if status === 'loading'}
			<p>Contacting the API…</p>
		{:else if status === 'error'}
			<p class="err">⚠️ Could not reach the API.</p>
			<pre>{detail}</pre>
		{:else}
			<p class="ok">✅ Connected to the GHSCI API — catalog enums loaded.</p>
			<ul>
				{#each groups as g (g.name)}
					<li><code>{g.name}</code> — {g.count}</li>
				{/each}
			</ul>
		{/if}
	</section>
</main>

<style>
	main {
		max-width: 42rem;
		margin: 4rem auto;
		padding: 0 1.5rem;
		font-family: system-ui, sans-serif;
	}
	h1 {
		margin-bottom: 0.25rem;
	}
	.lede {
		color: #888;
		margin-top: 0;
	}
	.card {
		margin-top: 2rem;
		padding: 1.25rem 1.5rem;
		border: 1px solid #3a3a3a;
		border-radius: 8px;
	}
	.ok {
		color: #6ee7a8;
	}
	.err {
		color: #ff8a8a;
	}
	ul {
		columns: 2;
		margin: 0.5rem 0 0;
	}
	code {
		font-family: ui-monospace, monospace;
	}
</style>
