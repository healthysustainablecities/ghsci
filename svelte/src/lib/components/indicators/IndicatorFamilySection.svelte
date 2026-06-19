<script lang="ts">
	// One collapsible family card (read-only status view): a header (icon, name,
	// computed count, progress bar) over a refined table of the family's
	// indicators (one row per catalog item). Counts/progress and per-row status
	// reflect the in-flight run live via `live` (slug → task status), so the card
	// advances as indicators finish computing.
	import { MediaQuery } from 'svelte/reactivity';
	import FamilyCard from './FamilyCard.svelte';
	import IndicatorStatusBadge from './IndicatorStatusBadge.svelte';
	import { isComputed, indicatorState, type FamilyGroup } from './logical';

	let {
		group,
		collapsed,
		running,
		live,
		onToggle
	}: {
		group: FamilyGroup;
		collapsed: boolean;
		running: boolean;
		live: Map<string, string> | null;
		onToggle: () => void;
	} = $props();

	const Icon = $derived(group.icon);
	const total = $derived(group.rows.length);
	const computedCount = $derived(group.rows.filter((r) => isComputed(r, live)).length);
	const pct = $derived(total ? Math.round((computedCount / total) * 100) : 0);
	const desktop = new MediaQuery('min-width: 768px', true);

	function fmtWhen(iso: string | null | undefined): string {
		if (!iso) return '';
		return new Date(iso).toLocaleString();
	}
</script>

<FamilyCard {collapsed} {onToggle}>
	{#snippet header()}
		<Icon class="text-muted-foreground size-4 shrink-0" />
		<span class="font-semibold">{group.label}</span>
		<span class="text-muted-foreground text-xs tabular-nums">
			{computedCount}/{total}
		</span>
		<div class="ml-auto flex w-28 items-center">
			<div class="bg-muted h-1.5 w-full overflow-hidden rounded-full">
				<div class="h-full rounded-full bg-emerald-500 transition-all" style="width: {pct}%"></div>
			</div>
		</div>
	{/snippet}

	{#if desktop.current}
		<div class="overflow-x-auto">
			<table class="min-w-[760px] w-full text-sm">
				<thead class="bg-muted/30 text-muted-foreground text-left text-xs uppercase">
					<tr>
						<th class="px-4 py-2 font-medium">Indicator</th>
						<th class="px-4 py-2 font-medium">Grain</th>
						<th class="px-4 py-2 font-medium">Unit</th>
						<th class="px-4 py-2 font-medium">Status</th>
						<th class="px-4 py-2 font-medium">Computed at</th>
					</tr>
				</thead>
				<tbody class="divide-y">
					{#each group.rows as row (row.slug)}
						{@const primaryState = indicatorState(row, live, running)}
						<tr class="hover:bg-muted/20">
							<td class="px-4 py-2">
								<div class="flex items-center gap-2">
									<span class="font-medium">{row.name}</span>
								</div>
								<div class="text-muted-foreground font-mono text-xs">{row.slug}</div>
							</td>
							<td class="px-4 py-2">
								<span
									class="bg-muted text-muted-foreground rounded px-1.5 py-0.5 font-mono text-xs"
								>
									{row.result_grain}
								</span>
							</td>
							<td class="text-muted-foreground px-4 py-2">{row.unit ?? '—'}</td>
							<td class="px-4 py-2">
								<IndicatorStatusBadge state={primaryState} />
							</td>
							<td class="text-muted-foreground px-4 py-2 text-xs tabular-nums">
								{primaryState === 'computed' ? fmtWhen(row.completed_at) : ''}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{:else}
		<div class="divide-y">
			{#each group.rows as row (row.slug)}
				{@const primaryState = indicatorState(row, live, running)}
				<div class="space-y-2 px-4 py-3">
					<div class="flex items-start justify-between gap-3">
						<div class="min-w-0">
							<div class="text-sm font-medium leading-snug">{row.name}</div>
							<div class="text-muted-foreground mt-0.5 break-all font-mono text-xs">
								{row.slug}
							</div>
						</div>
						<IndicatorStatusBadge state={primaryState} />
					</div>

					<div class="text-muted-foreground flex flex-wrap gap-1.5 text-xs">
						<span class="bg-muted rounded px-1.5 py-0.5 font-mono">{row.result_grain}</span>
						{#if row.unit}
							<span class="bg-muted rounded px-1.5 py-0.5">{row.unit}</span>
						{/if}
						{#if primaryState === 'computed' && row.completed_at}
							<span class="bg-muted rounded px-1.5 py-0.5 tabular-nums">
								{fmtWhen(row.completed_at)}
							</span>
						{/if}
					</div>
				</div>
			{/each}
		</div>
	{/if}
</FamilyCard>
