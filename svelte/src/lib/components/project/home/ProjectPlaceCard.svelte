<script lang="ts">
	// The project card that floats over the study-area map: identity, the single
	// current condition (the state block, passed as children), the figures the city
	// is known by, where it sits among the 25 reference cities, the ONE next action,
	// and — once there are results — compare, report and share.
	import type { Snippet } from 'svelte';
	import { ArrowRight, Columns3 } from '@lucide/svelte';
	import type { WorkspaceReports } from '#lib/api/workspace.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn, formatNumber } from '#lib/utils.js';
	import type { Condition } from '#lib/workflow/vocabulary.js';
	import CityCardShare from './CityCardShare.svelte';
	import CityReportMenu from './CityReportMenu.svelte';
	import { RANKS, type HeadlineFigure, type Rank } from './citySummary.js';

	let {
		name,
		meta = [],
		description = '',
		condition,
		conditionLabel,
		action,
		editHref,
		figures = [],
		ranks = null,
		project = null,
		reports = null,
		children
	}: {
		name: string;
		meta?: string[];
		description?: string;
		condition: Condition;
		conditionLabel: string;
		action: { label: string; href: string };
		editHref: string;
		figures?: HeadlineFigure[];
		ranks?: Record<Rank, number> | null;
		project?: { projectId: string; name: string } | null;
		reports?: WorkspaceReports | null;
		children?: Snippet;
	} = $props();

	// Shares to a tenth, like every share on the page; small scores (walkability,
	// daily needs out of 3) to a hundredth, where a tenth would hide real gaps;
	// counts whole.
	const format = (figure: HeadlineFigure) =>
		formatNumber(
			figure.value,
			figure.unit === '%'
				? { minimumFractionDigits: 1, maximumFractionDigits: 1 }
				: { maximumFractionDigits: Math.abs(figure.value) >= 10 ? 0 : 2 }
		);

	const RANK_COUNT: Record<Rank, (inputs: { count: number }) => string> = {
		top: m.rank_count_top,
		above: m.rank_count_above,
		below: m.rank_count_below,
		bottom: m.rank_count_bottom
	};
	const RANK_CHIP: Record<Rank, string> = {
		top: 'bg-blue-100 text-blue-900 dark:bg-blue-950 dark:text-blue-200',
		above: 'bg-blue-50 text-blue-700 dark:bg-blue-950/50 dark:text-blue-300',
		below: 'bg-orange-50 text-orange-800 dark:bg-orange-950/50 dark:text-orange-200',
		bottom: 'bg-orange-100 text-orange-900 dark:bg-orange-950 dark:text-orange-100'
	};
	const rankChips = $derived(
		ranks
			? RANKS.filter((rank) => ranks[rank] > 0).map((rank) => ({ rank, count: ranks[rank] }))
			: []
	);
</script>

<article
	aria-labelledby="project-card-title"
	class="bg-card text-card-foreground ring-foreground/5 w-full rounded-2xl border p-5 shadow-xl ring-1"
>
	<div class="flex items-center justify-between gap-3">
		<!-- No pill until the condition is actually known: an empty label means the
			 state query has not answered, and a dot with a confident word would be a
			 claim rather than a report. -->
		{#if conditionLabel}
			<span class="bg-muted inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs">
				<span
					class={cn('size-2 shrink-0 rounded-full', conditionDotClass(condition))}
					aria-hidden="true"
				></span>
				<span class={cn('font-semibold', conditionTextClass(condition))}>{conditionLabel}</span>
			</span>
		{:else}
			<span></span>
		{/if}
		<a href={editHref} class="text-sm font-medium text-sky-700 hover:underline dark:text-sky-400">
			{m.project_edit_region()}
		</a>
	</div>

	<h1
		id="project-card-title"
		class="mt-3 text-2xl leading-tight font-semibold tracking-[-0.02em] md:text-[1.75rem]"
	>
		{name || m.project_unnamed()}
	</h1>
	<!-- One line of text, not a row of bordered chips. -->
	<div class="text-muted-foreground mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-sm">
		{#each meta as segment, index (segment)}
			{#if index > 0}<span aria-hidden="true" class="opacity-50">·</span>{/if}
			<span class="tabular-nums">{segment}</span>
		{/each}
	</div>
	{#if description}
		<p class="text-muted-foreground mt-2 line-clamp-2 text-sm">{description}</p>
	{/if}

	{#if children}
		<div class="mt-4">{@render children()}</div>
	{/if}

	{#if figures.length}
		<dl class="bg-border mt-4 grid grid-cols-2 gap-px overflow-hidden rounded-xl border">
			{#each figures as figure (figure.key)}
				<div class="bg-card px-3.5 py-3">
					<dt class="text-muted-foreground text-xs">{figure.label}</dt>
					<dd class="mt-0.5 flex items-baseline gap-1">
						<span class="text-xl font-semibold tracking-[-0.02em] tabular-nums">
							{format(figure)}{figure.unit === '%' ? '%' : ''}
						</span>
						{#if figure.unit !== '%'}
							<span class="text-muted-foreground text-xs">{figure.unit}</span>
						{/if}
					</dd>
				</div>
			{/each}
		</dl>
	{/if}

	{#if rankChips.length}
		<a href="#rankings" class="bg-muted/50 hover:bg-muted mt-3 block rounded-xl border px-3 py-2.5">
			<span class="text-muted-foreground block text-xs">{m.city_rank_among()}</span>
			<span class="mt-1.5 flex flex-wrap gap-1.5">
				{#each rankChips as chip (chip.rank)}
					<span class={cn('rounded-full px-2 py-0.5 text-xs font-semibold', RANK_CHIP[chip.rank])}>
						{RANK_COUNT[chip.rank]({ count: chip.count })}
					</span>
				{/each}
			</span>
		</a>
	{/if}

	<Button href={action.href} data-role="next-action" size="lg" class="mt-4 h-11 w-full text-sm">
		{action.label}
		<ArrowRight class="size-4" aria-hidden="true" />
	</Button>

	{#if project}
		<div class="mt-3 flex flex-wrap gap-2">
			<Button
				variant="outline"
				size="sm"
				href={`/compare?projects=${encodeURIComponent(project.projectId)}`}
			>
				<Columns3 />
				{m.compare_action()}
			</Button>
			{#if reports?.items?.length}
				<CityReportMenu {reports} />
			{/if}
			<CityCardShare {...project} />
		</div>
	{/if}
</article>
