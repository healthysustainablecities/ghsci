<script lang="ts">
	// Where an indicator is chosen: the published metrics in the family cards
	// Settings › Indicators uses, grouped by topic.
	//
	// While a run computes the set it previews what is coming — each topic and how
	// many metrics it will offer — as plain rows: nothing here can be opened yet,
	// so nothing looks openable. Progress stays one line; the step-by-step view is
	// the workflow panel's, and repeating it here would say everything twice.
	// Once the set publishes the same cards open into their metrics, searchable,
	// and a click maps one.
	import type { Component } from 'svelte';
	import { SvelteSet } from 'svelte/reactivity';
	import { Boxes, Building2, Check, Footprints, LayoutGrid, MapPin, Search } from '@lucide/svelte';
	import FamilyCard from '#lib/components/indicators/FamilyCard.svelte';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import { metricsByTopic } from '#lib/components/analysis/indicatorModel.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import { cn } from '#lib/utils.js';
	import { TOUR_ANCHORS } from '#lib/onboarding/tourAnchors.js';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();
	let search = $state('');
	const collapsed = new SvelteSet<string>();

	// Keyed by the catalog's topic labels (backend `TOPICS`); anything new gets the
	// neutral glyph rather than no card.
	const TOPIC_ICONS: Record<string, Component> = {
		'Access to destinations': MapPin,
		Walkability: Footprints,
		'Density and street connectivity': LayoutGrid,
		'City profile': Building2
	};
	const topicIcon = (label: string): Component => TOPIC_ICONS[label] ?? Boxes;

	const groups = $derived(metricsByTopic(workspace.metrics, search));

	function toggle(label: string): void {
		if (collapsed.has(label)) collapsed.delete(label);
		else collapsed.add(label);
	}
</script>

<div class="min-w-0 space-y-3" data-testid="indicators-panel" data-tour={TOUR_ANCHORS.indicator}>
	{#if workspace.indicatorProgress}
		{@const progress = workspace.indicatorProgress}
		<div class="space-y-1">
			<div class="flex items-center gap-2 text-sm">
				<Spinner class={`size-3.5 ${conditionTextClass('busy')}`} aria-hidden="true" />
				<span class="font-medium">Computing</span>
				<span class="text-muted-foreground ml-auto text-xs tabular-nums">
					{progress.done} of {progress.total}
				</span>
			</div>
			<p class="text-muted-foreground text-[11px]">
				These open on the map when all are computed. Progress by step is in the workflow panel.
			</p>
		</div>
		<ul class="space-y-2" aria-label="Indicators being computed">
			{#each workspace.upcomingTopics as topic (topic.label)}
				{@const Icon = topicIcon(topic.label)}
				<li
					class="bg-card text-card-foreground flex items-center gap-3 rounded-xl border px-4 py-3 shadow-sm"
				>
					<Icon class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
					<span class="min-w-0 leading-snug font-semibold">{topic.label}</span>
					<span class="text-muted-foreground ml-auto text-xs tabular-nums">{topic.count}</span>
				</li>
			{/each}
		</ul>
	{:else}
		<label
			class="border-input bg-background focus-within:ring-ring flex h-9 items-center gap-2 rounded-lg border px-2.5 focus-within:ring-2"
		>
			<Search class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
			<input
				bind:value={search}
				type="search"
				placeholder="Search indicators…"
				aria-label="Search indicators"
				class="placeholder:text-muted-foreground h-full w-full min-w-0 bg-transparent text-sm outline-none"
			/>
		</label>
		{#each groups as group (group.label)}
			{@const Icon = topicIcon(group.label)}
			<!-- A search opens every card it matched in, so a hit is never hidden. -->
			<FamilyCard
				collapsed={!search.trim() && collapsed.has(group.label)}
				onToggle={() => toggle(group.label)}
			>
				{#snippet header()}
					<Icon class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
					<span class="min-w-0 leading-snug font-semibold">{group.label}</span>
					<span class="text-muted-foreground ml-auto text-xs tabular-nums">
						{group.metrics.length}
					</span>
				{/snippet}
				<ul class="divide-y" aria-label={group.label}>
					{#each group.metrics as metric (metric.key)}
						{@const selected = metric.key === workspace.selectedFamilyKey}
						<li>
							<button
								type="button"
								aria-pressed={selected}
								title={metric.summary}
								onclick={() => workspace.selectFamily(metric.key)}
								class={cn(
									'hover:bg-accent flex w-full items-center gap-3 px-4 py-2.5 text-left text-sm',
									selected && 'bg-accent'
								)}
							>
								<span class="min-w-0 flex-1 truncate">{metric.label}</span>
								{#if selected}
									<Check class="size-4 shrink-0" aria-hidden="true" />
								{/if}
							</button>
						</li>
					{/each}
				</ul>
			</FamilyCard>
		{:else}
			<p class="text-muted-foreground py-4 text-center text-xs">
				No indicator matches “{search.trim()}”.
			</p>
		{/each}
	{/if}
</div>
