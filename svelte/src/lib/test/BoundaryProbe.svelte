<script lang="ts">
	// Test fixture for <svelte:boundary> + RenderFailure: throws on first
	// render, succeeds after reset — the "transient map failure" shape.
	import { RenderFailure } from '#lib/components/ui/render-failure/index.js';

	let { fail = $bindable(true) }: { fail?: boolean } = $props();
</script>

<svelte:boundary>
	{#if fail}
		{(() => {
			throw new Error('tiles exploded');
		})()}
	{/if}
	<p>content rendered</p>
	{#snippet failed(error, reset)}
		<RenderFailure
			title="The probe failed to render"
			{error}
			reset={() => {
				fail = false;
				reset();
			}}
		/>
	{/snippet}
</svelte:boundary>
