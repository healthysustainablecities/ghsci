<script lang="ts">
	// One collapsible family card: a header (icon, name, computed count, progress
	// bar) over a refined table of the family's logical indicators. Renders one
	// row per LogicalIndicator — modern↔legacy pairs are already merged upstream.
	// Counts/progress and per-row status reflect the in-flight run live via `live`
	// (slug → task status), so the card advances as indicators finish computing.
	import { ChevronDown } from '@lucide/svelte';
	import { cn } from '$lib/utils';
	import IndicatorStatusBadge from './IndicatorStatusBadge.svelte';
	import { isComputed, indicatorState, type FamilyGroup } from './logical';

	let {
		group,
		collapsed,
		running,
		compareLegacy,
		live,
		onToggle
	}: {
		group: FamilyGroup;
		collapsed: boolean;
		running: boolean;
		compareLegacy: boolean;
		live: Map<string, string> | null;
		onToggle: () => void;
	} = $props();

	const Icon = $derived(group.icon);
	const total = $derived(group.rows.length);
	const computedCount = $derived(group.rows.filter((r) => isComputed(r.primary, live)).length);
	const pct = $derived(total ? Math.round((computedCount / total) * 100) : 0);

	function fmtWhen(iso: string | null | undefined): string {
		if (!iso) return '';
		return new Date(iso).toLocaleString();
	}
</script>

<section class="bg-card text-card-foreground overflow-hidden rounded-xl border shadow-sm">
	<button
		type="button"
		onclick={onToggle}
		aria-expanded={!collapsed}
		class="hover:bg-muted/40 flex w-full items-center gap-3 px-4 py-3 text-left"
	>
		<ChevronDown
			class={cn(
				'text-muted-foreground size-4 shrink-0 transition-transform',
				collapsed && '-rotate-90'
			)}
		/>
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
	</button>

	{#if !collapsed}
		<div class="border-t">
			<table class="w-full text-sm">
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
					{#each group.rows as row (row.key)}
						{@const primaryState = indicatorState(row.primary, live, running)}
						<tr class="hover:bg-muted/20">
							<td class="px-4 py-2">
								<div class="flex items-center gap-2">
									<span class="font-medium">{row.primary.name}</span>
									{#if row.legacy && !compareLegacy}
										<span
											title="Has a legacy-v0 formula variant — turn on Compare legacy to see it"
											class="rounded border border-amber-500/30 px-1 py-0.5 text-[10px] font-medium text-amber-600 dark:text-amber-400"
										>
											legacy
										</span>
									{/if}
								</div>
								<div class="text-muted-foreground font-mono text-xs">{row.primary.slug}</div>
							</td>
							<td class="px-4 py-2">
								<span
									class="bg-muted text-muted-foreground rounded px-1.5 py-0.5 font-mono text-xs"
								>
									{row.primary.result_grain}
								</span>
							</td>
							<td class="text-muted-foreground px-4 py-2">{row.primary.unit ?? '—'}</td>
							<td class="px-4 py-2">
								{#if compareLegacy && row.legacy}
									<div class="flex flex-col gap-1">
										<IndicatorStatusBadge prefix="Modern" state={primaryState} />
										<IndicatorStatusBadge
											prefix="Legacy"
											state={indicatorState(row.legacy, live, running)}
										/>
									</div>
								{:else}
									<IndicatorStatusBadge state={primaryState} />
								{/if}
							</td>
							<td class="text-muted-foreground px-4 py-2 text-xs tabular-nums">
								{primaryState === 'computed' ? fmtWhen(row.primary.completed_at) : ''}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</section>
