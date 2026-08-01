<script lang="ts">
	// ponytail: UNUSED as of 2026-08-01 — its only importer is IndicatorCatalog.svelte,
	// itself superseded. Holds the rich per-indicator row (slug, unit, completed_at,
	// status badge, description tooltip) that the compact rail list deliberately drops.
	// Kept as the raw material for an expandable-row view; delete with IndicatorCatalog.
	// One collapsible category card (read-only status view): a header (icon, name,
	// computed-grain count, progress bar) over a list of the category's metrics —
	// ONE expandable row per metric, not one row per slug. A multi-grain metric
	// (sample point → grid → city) shows a rolled-up status; expanding it reveals
	// the per-grain child rows (slug + grain + unit + its own status). Counts and
	// states reflect the in-flight run live via `live` (slug → task status).
	import FamilyCard from './FamilyCard.svelte';
	import IndicatorStatusBadge from './IndicatorStatusBadge.svelte';
	import { HelpHint } from '$lib/components/ui/help-hint';
	import { Progress } from '$lib/components/ui/progress';
	import { GRAIN_LABELS } from './families';
	import { aggregateState, computedCount, indicatorState, type MetricCardGroup } from './logical';
	import { ChevronRight } from '@lucide/svelte';
	import { SvelteSet } from 'svelte/reactivity';

	let {
		group,
		collapsed,
		running,
		live,
		onToggle
	}: {
		group: MetricCardGroup;
		collapsed: boolean;
		running: boolean;
		live: Map<string, string> | null;
		onToggle: () => void;
	} = $props();

	const Icon = $derived(group.icon);
	// Card count stays grain- (slug-) based — compute is per-slug, so this matches
	// the headline progress and the actual unit of work.
	const total = $derived(group.metrics.reduce((n, m) => n + m.members.length, 0));
	const computed = $derived(group.metrics.reduce((n, m) => n + computedCount(m.members, live), 0));
	const pct = $derived(total ? Math.round((computed / total) * 100) : 0);

	// Which metric rows the user has expanded (multi-grain only).
	const expanded = new SvelteSet<string>();
	function toggleMetric(key: string) {
		if (expanded.has(key)) expanded.delete(key);
		else expanded.add(key);
	}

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
			{computed}/{total}
		</span>
		<div class="ml-auto flex w-28 items-center">
			<Progress value={pct} variant="success" class="h-1.5" />
		</div>
	{/snippet}

	<ul class="divide-y">
		{#each group.metrics as metric (metric.key)}
			{@const multi = metric.members.length > 1}
			{@const isOpen = expanded.has(metric.key)}
			{@const rollup = aggregateState(metric.members, live, running)}
			{@const done = computedCount(metric.members, live)}
			<li>
				{#if multi}
					<!-- Expandable parent: grain-neutral metric name + rolled-up status. The
						 help popover sits OUTSIDE the toggle button (no nested buttons). -->
					<div class="hover:bg-muted/30 flex items-center pr-3">
						<button
							type="button"
							class="flex flex-1 items-center gap-3 px-4 py-2.5 text-left"
							aria-expanded={isOpen}
							aria-controls={`grains-${metric.key}`}
							onclick={() => toggleMetric(metric.key)}
						>
							<ChevronRight
								class="text-muted-foreground size-4 shrink-0 transition-transform {isOpen
									? 'rotate-90'
									: ''}"
								aria-hidden="true"
							/>
							<span class="min-w-0 flex-1 truncate text-sm font-medium">{metric.name}</span>
							<span class="text-muted-foreground text-xs tabular-nums">
								{done}/{metric.members.length} grains
							</span>
							<IndicatorStatusBadge state={rollup} />
						</button>
						{#if metric.description}
							<HelpHint
								content={metric.description}
								title={metric.name}
								label="What this measures"
							/>
						{/if}
					</div>
					{#if isOpen}
						<ul id={`grains-${metric.key}`} class="bg-muted/20 divide-y">
							{#each metric.members as child (child.slug)}
								{@const state = indicatorState(child, live, running)}
								<li class="flex items-center gap-3 py-2 pr-4 pl-11">
									<span
										class="bg-muted text-muted-foreground rounded px-1.5 py-0.5 font-mono text-xs"
									>
										{GRAIN_LABELS[child.result_grain] ?? child.result_grain}
									</span>
									<div class="min-w-0 flex-1">
										<div class="text-muted-foreground truncate font-mono text-xs">
											{child.slug}
										</div>
									</div>
									{#if child.unit}
										<span class="text-muted-foreground text-xs">{child.unit}</span>
									{/if}
									{#if state === 'computed' && child.completed_at}
										<span class="text-muted-foreground text-xs tabular-nums">
											{fmtWhen(child.completed_at)}
										</span>
									{/if}
									<IndicatorStatusBadge {state} />
								</li>
							{/each}
						</ul>
					{/if}
				{:else}
					<!-- Single-grain metric: a static row (no pointless chevron). -->
					{@const child = metric.members[0]}
					<div class="flex items-center gap-3 px-4 py-2.5">
						<span class="min-w-0 flex-1">
							<span class="text-sm font-medium">{metric.name}</span>
							<span class="text-muted-foreground ml-2 font-mono text-xs">{child.slug}</span>
						</span>
						{#if child.unit}
							<span class="text-muted-foreground text-xs">{child.unit}</span>
						{/if}
						{#if rollup === 'computed' && child.completed_at}
							<span class="text-muted-foreground text-xs tabular-nums">
								{fmtWhen(child.completed_at)}
							</span>
						{/if}
						<IndicatorStatusBadge state={rollup} />
						{#if metric.description}
							<HelpHint
								content={metric.description}
								title={metric.name}
								label="What this measures"
							/>
						{/if}
					</div>
				{/if}
			</li>
		{/each}
	</ul>
</FamilyCard>
