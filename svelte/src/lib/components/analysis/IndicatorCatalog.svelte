<script lang="ts">
	// The indicator catalog: every registered metric grouped into families, each row
	// carrying its own computed/pending status and timestamp.
	//
	// Extracted from the Indicators page so the Analysis workspace keeps per-metric
	// status. This is why the catalog became a panel rather than being deleted: a
	// metric *selector* answers "which surface am I reading?", but only this answers
	// "which of these has actually been computed, and when?".
	//
	// The catalog ALWAYS renders — it is the registered-indicator list, never gated
	// on project state. A project with nothing computed simply reads 0 / N.
	import { SvelteSet } from 'svelte/reactivity';
	import IndicatorFamilySection from '$lib/components/indicators/IndicatorFamilySection.svelte';
	import type { MetricCardGroup } from '$lib/components/indicators/logical';

	let {
		groups,
		running = false,
		live = null,
		onSelect
	}: {
		groups: MetricCardGroup[];
		running?: boolean;
		/** Per-slug task status while a run is in flight (transient row states). */
		live?: Map<string, string> | null;
		/** Selecting a metric paints it on the workspace map. */
		onSelect?: (key: string) => void;
	} = $props();

	// Families default to EXPANDED; this tracks which the user has collapsed.
	const collapsed = new SvelteSet<string>();
	function toggle(key: string) {
		if (collapsed.has(key)) collapsed.delete(key);
		else collapsed.add(key);
	}
</script>

<div class="space-y-2" data-testid="indicator-catalog">
	{#each groups as group (group.key)}
		<div
			role="presentation"
			onclick={() => onSelect?.(group.key)}
			onkeydown={(e) => {
				if (e.key === 'Enter') onSelect?.(group.key);
			}}
		>
			<IndicatorFamilySection
				{group}
				collapsed={collapsed.has(group.key)}
				{running}
				{live}
				onToggle={() => toggle(group.key)}
			/>
		</div>
	{/each}
</div>
