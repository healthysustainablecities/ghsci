<script lang="ts">
	// One collapsible family card in the settings editor: a header (icon, name,
	// indicator count, "N customised") over the family's IndicatorConfigRow list.
	import { projectStore, type IndicatorsCfg } from '#lib/stores/project.svelte.js';
	import FamilyCard from './FamilyCard.svelte';
	import IndicatorConfigRow from './IndicatorConfigRow.svelte';
	import type { FamilyGroup } from './logical';
	import * as m from '#lib/paraglide/messages.js';

	let {
		group,
		collapsed,
		onToggle
	}: {
		group: FamilyGroup;
		collapsed: boolean;
		onToggle: () => void;
	} = $props();

	const Icon = $derived(group.icon);
	const cfg = $derived(
		(projectStore.config.indicators ?? { overrides: {}, disabled: [] }) as IndicatorsCfg
	);
	const customised = $derived(
		group.rows.filter((r) => {
			const s = r.slug;
			return cfg.disabled.includes(s) || Object.keys(cfg.overrides[s] ?? {}).length > 0;
		}).length
	);
</script>

<FamilyCard {collapsed} {onToggle}>
	{#snippet header()}
		<Icon class="text-muted-foreground size-4 shrink-0" />
		<span class="font-semibold">{group.label}</span>
		<span class="text-muted-foreground text-xs tabular-nums">{group.rows.length}</span>
		{#if customised > 0}
			<span class="text-primary ml-auto text-xs font-medium">
				{m.indicator_family_customised({ count: customised })}
			</span>
		{/if}
	{/snippet}

	<div class="divide-y">
		{#each group.rows as row (row.slug)}
			<IndicatorConfigRow {row} />
		{/each}
	</div>
</FamilyCard>
