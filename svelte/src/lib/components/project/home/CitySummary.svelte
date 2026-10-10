<script lang="ts">
	// The city's whole-city figures, once results are published: one tile per
	// figure, grouped by the catalog's topics. Access shares carry the 25-city
	// median the spatial report draws them against, from the same reference.
	// `project` adds its actions: compare with other cities, share the city card,
	// and download the report when one is published (`reports`).
	import { topicIcon } from '#lib/components/indicators/families.js';
	import { Columns3 } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { WorkspaceReports } from '#lib/api/workspace.js';
	import CityCardShare from './CityCardShare.svelte';
	import CityReportMenu from './CityReportMenu.svelte';
	import { formatDate, formatNumber } from '#lib/utils.js';
	import type { CityTile } from './citySummary.js';

	let {
		sections,
		computedAt = null,
		project = null,
		reports = null
	}: {
		sections: { label: string; tiles: CityTile[] }[];
		computedAt?: string | null;
		project?: { projectId: string; name: string } | null;
		reports?: WorkspaceReports | null;
	} = $props();

	const format = (value: number) =>
		formatNumber(value, { maximumFractionDigits: Math.abs(value) >= 100 ? 0 : 1 });
	const percent = (value: number) => `${Math.min(100, Math.max(0, value))}%`;
</script>

<section aria-labelledby="city-summary-title" class="space-y-5" data-testid="city-summary">
	<div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
		<div>
			<h2 id="city-summary-title" class="text-base font-semibold">City summary</h2>
			{#if computedAt}
				<p class="text-muted-foreground mt-0.5 text-xs">
					Whole-city figures · computed {formatDate(computedAt)}
				</p>
			{/if}
		</div>
		{#if project}
			<div class="flex gap-2">
				<Button
					variant="outline"
					size="sm"
					href={`/compare?projects=${encodeURIComponent(project.projectId)}`}
				>
					<Columns3 />
					Compare
				</Button>
				{#if reports?.items?.length}
					<CityReportMenu {reports} />
				{/if}
				<CityCardShare {...project} />
			</div>
		{/if}
	</div>
	{#each sections as section (section.label)}
		{@const Icon = topicIcon(section.label)}
		<div class="space-y-2.5">
			<h3 class="flex items-center gap-2 text-sm font-semibold">
				<Icon class="text-muted-foreground size-4" aria-hidden="true" />
				{section.label}
			</h3>
			<ul class="grid gap-3 sm:grid-cols-2 lg:grid-cols-4" aria-label={section.label}>
				{#each section.tiles as tile (tile.key)}
					<li class="bg-card text-card-foreground flex flex-col rounded-xl border p-4 shadow-sm">
						<p class="text-muted-foreground text-xs">{tile.label}</p>
						<p class="mt-1 flex flex-wrap items-baseline gap-x-1.5">
							<span class="text-2xl font-semibold tabular-nums">{format(tile.value)}</span>
							<span class="text-muted-foreground text-xs">{tile.unit}</span>
						</p>
						<p class="text-muted-foreground mt-1 mb-3 line-clamp-2 text-xs">{tile.summary}</p>
						{#if tile.reference}
							{@const median = tile.reference.p50}
							<div
								class="bg-muted relative mt-auto h-1.5 rounded-full"
								role="img"
								aria-label={`${format(tile.value)}%, against a 25-city median of ${format(median)}%`}
							>
								<div
									class="bg-muted-foreground/45 absolute inset-y-0 left-0 rounded-full"
									style:width={percent(tile.value)}
								></div>
								<div
									class="bg-foreground absolute -top-1 h-3.5 w-0.5 -translate-x-1/2 rounded-full"
									style:left={percent(median)}
								></div>
							</div>
							<p class="text-muted-foreground mt-1.5 text-[11px]">
								25-city median {format(median)}%
							</p>
						{/if}
					</li>
				{/each}
			</ul>
		</div>
	{/each}
</section>
