<script lang="ts">
	import ThresholdControl from '$lib/components/settings/ThresholdControl.svelte';
	import { projectStore, disabledThreshold } from '$lib/stores/project.svelte';

	// Seed the open-space section (the frontend draft previously omitted it) so the
	// threshold control has an object to bind to. Seeds to the backend Threshold
	// defaults, so opening the page changes nothing semantically.
	$effect(() => {
		const cfg = projectStore.config;
		if (!cfg.open_space) cfg.open_space = {};
		if (!cfg.open_space.threshold) {
			cfg.open_space.threshold = disabledThreshold();
		}
	});
	const os = $derived(projectStore.config.open_space);
</script>

<div class="max-w-xl space-y-6">
	{#if os?.threshold}
		<div class="bg-card text-card-foreground space-y-6 rounded-xl border p-6 shadow-sm">
			<ThresholdControl
				bind:threshold={os.threshold}
				label="Minimum public area"
				unit="ha"
				description="Drop public open spaces whose area is below this many hectares — e.g. ignore tiny verges and slivers. Off by default: every detected open space is kept."
			/>
		</div>
	{/if}
</div>
