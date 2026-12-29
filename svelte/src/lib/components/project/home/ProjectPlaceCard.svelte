<script lang="ts">
	// The project card that floats over the study-area map: identity, where
	// the project stands (the state block, passed as children), the facts of the
	// city itself, the next action (none during a run), and — once there are results — compare,
	// report and share. Current results have the city profile instead.
	import type { Snippet } from 'svelte';
	import { ArrowRight, Columns3 } from '@lucide/svelte';
	import type { WorkspaceReports } from '#lib/api/workspace.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatNumber } from '#lib/utils.js';
	import CityReportMenu from './CityReportMenu.svelte';
	import type { CityFact } from './citySummary.js';

	let {
		name,
		meta = [],
		description = '',
		action,
		editHref,
		facts = [],
		links = [],
		compareId = null,
		reports = null,
		children
	}: {
		name: string;
		meta?: string[];
		description?: string;
		action?: { label: string; href?: string; onclick?: () => void };
		editHref: string;
		facts?: CityFact[];
		/** What the project holds, as links, when the outputs need no other word. */
		links?: { label: string; href: string }[];
		compareId?: string | null;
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
	<h1
		id="project-card-title"
		class="text-2xl leading-tight font-semibold tracking-[-0.02em] md:text-[1.75rem]"
	>
		{name || m.project_unnamed()}
	</h1>
	<!-- One line of text, not a row of bordered chips. -->
	<div class="text-muted-foreground mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-sm">
		{#each meta as segment, index (segment)}
			{#if index > 0}<span aria-hidden="true" class="opacity-50">·</span>{/if}
			<span class="tabular-nums">{segment}</span>
		{/each}
		<a
			href={editHref}
			class="touch-area font-medium text-sky-700 hover:underline dark:text-sky-400"
		>
			{m.project_edit_region()}
		</a>
	</div>
	{#if description}
		<p class="text-muted-foreground mt-2 line-clamp-2 text-sm">{description}</p>
	{/if}

	{#if children}
		<div class="mt-4">{@render children()}</div>
	{/if}

	{#if facts.length}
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

	{#if action}
		<Button
			href={action.href}
			onclick={action.onclick}
			data-role="next-action"
			size="lg"
			class="mt-4 h-11 w-full text-sm"
		>
			{action.label}
			<ArrowRight class="size-4" aria-hidden="true" />
		</Button>
	{/if}

	{#if compareId}
		<div class="mt-3 flex flex-wrap gap-2">
			<Button
				variant="outline"
				size="sm"
				href={`/compare?projects=${encodeURIComponent(compareId)}`}
			>
				<Columns3 />
				{m.compare_action()}
			</Button>
			{#if reports?.items?.length}
				<CityReportMenu {reports} />
			{/if}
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
