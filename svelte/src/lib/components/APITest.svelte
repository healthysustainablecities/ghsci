<script lang="ts">
	import { api } from '$lib/api/client';
	import type { components } from '$lib/types/api';

	type IndicatorSchema = components['schemas']['IndicatorSchema'];

	let indicators = $state<IndicatorSchema[]>([]);
	let loading = $state(true);
	let error = $state<string | null>(null);

	$effect(() => {
		(async () => {
			try {
				loading = true;
				error = null;
				const response = await api.GET('/api/v1/indicators');

				if (response.data) {
					indicators = response.data;
				} else {
					// Handle error case
					const apiError = (response as { error?: unknown }).error;
					if (apiError instanceof Error) {
						error = apiError.message;
					} else if (typeof apiError === 'object' && apiError !== null) {
						const errorObj = apiError as { message?: string; detail?: string };
						error = errorObj.message || errorObj.detail || 'Failed to fetch indicators';
					} else {
						error = 'Failed to fetch indicators';
					}
					indicators = [];
				}
			} catch (err) {
				error = err instanceof Error ? err.message : 'Unknown error occurred';
				indicators = [];
			} finally {
				loading = false;
			}
		})();
	});
</script>

<section>
	<h4>Indicators</h4>

	{#if loading}
		<p>Loading indicators…</p>
	{:else if error}
		<p><strong>Error:</strong> {error}</p>
	{:else if indicators.length === 0}
		<p>No indicators found.</p>
	{:else}
		<ul>
			{#each indicators as indicator (indicator.id)}
				<div style="padding:10px;border: solid 1px #ccc; margin-bottom:10px;">
					<li>
						<p><b>{indicator.name}</b></p>
						<p><code>{indicator.id}</code></p>
						<p>{indicator.description}</p>
						<p>
							Version: {indicator.version}
							{#if indicator.units}
								• {indicator.units}{/if}
							{#if indicator.category}
								• {indicator.category}{/if}
						</p>
					</li>
				</div>
			{/each}
		</ul>

		<p>Total indicators: <strong>{indicators.length}</strong></p>
	{/if}
</section>
