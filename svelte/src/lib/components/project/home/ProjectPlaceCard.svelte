<script lang="ts">
	// The project card that floats over the study-area map: identity, the single
	// current condition (the state block, passed as children), the facts of the
	// city itself, the ONE next action, and — once there are results — compare,
	// report and share. The results themselves are the city summary's, below.
	import type { Snippet } from 'svelte';
	import { ArrowRight, Columns3 } from '@lucide/svelte';
	import type { WorkspaceReports } from '#lib/api/workspace.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn, formatNumber } from '#lib/utils.js';
	import type { Condition } from '#lib/workflow/vocabulary.js';
	import CityCardShare from './CityCardShare.svelte';
	import CityReportMenu from './CityReportMenu.svelte';
	import type { CityTile } from './citySummary.js';

	let {
		name,
		meta = [],
		description = '',
		condition,
		conditionLabel,
		action,
		editHref,
		facts = [],
		factsPending = false,
		links = [],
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
		facts?: CityTile[];
		/** The facts exist but cannot be read while data preparation rebuilds them. */
		factsPending?: boolean;
		/** What the project holds, as links, when the outputs need no other word. */
		links?: { label: string; href: string }[];
		project?: { projectId: string; name: string } | null;
		reports?: WorkspaceReports | null;
		children?: Snippet;
	} = $props();

	// Counts and areas whole; a small value to a hundredth.
	const format = (value: number) =>
		formatNumber(value, { maximumFractionDigits: Math.abs(value) >= 10 ? 0 : 2 });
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

	{#if factsPending && !facts.length}
		<div
			class="bg-border mt-4 grid grid-cols-2 gap-px overflow-hidden rounded-xl border"
			aria-hidden="true"
		>
			{#each { length: 4 }, index (index)}
				<div class="bg-card space-y-2 px-3.5 py-3">
					<Skeleton class="h-3 w-24" />
					<Skeleton class="h-6 w-20" />
				</div>
			{/each}
		</div>
	{:else if facts.length}
		<dl class="bg-border mt-4 grid grid-cols-2 gap-px overflow-hidden rounded-xl border">
			{#each facts as fact (fact.key)}
				<div class="bg-card px-3.5 py-3">
					<dt class="text-muted-foreground text-xs">{fact.label}</dt>
					<dd class="mt-0.5 flex flex-wrap items-baseline gap-x-1">
						<span class="text-xl font-semibold tracking-[-0.02em] tabular-nums">
							{format(fact.value)}
						</span>
						<span class="text-muted-foreground text-xs">{fact.unit}</span>
					</dd>
				</div>
			{/each}
		</dl>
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

	{#if links.length}
		<p
			class="text-muted-foreground mt-3 flex flex-wrap items-center gap-x-2 border-t pt-3 text-xs tabular-nums"
		>
			{#each links as link, index (link.href)}
				{#if index > 0}<span aria-hidden="true" class="opacity-50">·</span>{/if}
				<a href={link.href} class="hover:text-foreground hover:underline">{link.label}</a>
			{/each}
		</p>
	{/if}
</article>
