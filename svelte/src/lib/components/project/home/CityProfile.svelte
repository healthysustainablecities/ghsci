<script lang="ts">
	// The city at a glance: who it is, five headline shares of its residents, and what
	// to take away. Figures are the stored whole-city results; one the project has not
	// computed, or hides, has no row.
	import { ArrowRight } from '@lucide/svelte';
	import type { CityFigure } from '#lib/api/citySummary.js';
	import type { WorkspaceReports } from '#lib/api/workspace.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatDate, formatNumber } from '#lib/utils.js';
	import CityCardShare from './CityCardShare.svelte';
	import CityReportMenu from './CityReportMenu.svelte';
	import { factRows, HEADLINES, headlineRows } from './profile.js';

	let {
		projectId,
		name,
		figures,
		computedAt = null,
		pending = false,
		reports = null,
		dataHref,
		analysisHref,
		nextAction = true
	}: {
		projectId: string;
		name: string;
		figures: CityFigure[];
		computedAt?: string | null;
		/** The figures exist and are not read yet: their places are held. */
		pending?: boolean;
		reports?: WorkspaceReports | null;
		dataHref: string;
		analysisHref: string;
		/** Analysis is the page's one next action, unless a banner carries another. */
		nextAction?: boolean;
	} = $props();

	const facts = $derived(factRows(figures));
	const headlines = $derived(headlineRows(figures));
	// Counts and areas whole; a small value to a hundredth, as on the project card.
	const amount = (value: number) =>
		formatNumber(value, { maximumFractionDigits: Math.abs(value) >= 10 ? 0 : 2 });
	// To a tenth, as every share in the app (`formatHeadline`).
	const share = (value: number) =>
		formatNumber(value / 100, {
			style: 'percent',
			minimumFractionDigits: 1,
			maximumFractionDigits: 1
		});
</script>

<section aria-labelledby="city-profile-title" class="flex h-full flex-col p-5 lg:px-9 lg:py-8">
	<p class="text-muted-foreground text-xs font-semibold tracking-wider uppercase">
		{computedAt ? m.profile_kicker({ date: formatDate(computedAt) }) : m.profile_kicker_undated()}
	</p>
	<h1
		id="city-profile-title"
		class="mt-2 text-3xl leading-tight font-semibold tracking-[-0.015em] text-balance"
	>
		{name || m.project_unnamed()}
	</h1>
	<a href={dataHref} class="mt-1 self-start text-sm text-sky-700 hover:underline dark:text-sky-400">
		{m.profile_data_link()}
	</a>

	{#if pending}
		<div aria-hidden="true">
			<div class="mt-4 mb-5 flex gap-7">
				{#each { length: 3 }, index (index)}
					<Skeleton class="h-11 w-24" />
				{/each}
			</div>
			{#each HEADLINES as { slug } (slug)}
				<div class="flex items-center justify-between border-b py-3">
					<Skeleton class="h-4 w-3/5" />
					<Skeleton class="h-6 w-14" />
				</div>
			{/each}
		</div>
	{:else}
		{#if facts.length}
			<dl class="mt-4 mb-5 flex flex-wrap gap-x-7 gap-y-3">
				{#each facts as fact (fact.slug)}
					<div class="flex flex-col-reverse">
						<dt class="text-muted-foreground text-xs">{fact.label()}</dt>
						<dd class="text-lg font-semibold tabular-nums">
							{amount(fact.value)}{fact.unit ? ` ${fact.unit}` : ''}
						</dd>
					</div>
				{/each}
			</dl>
		{/if}
		{#if headlines.length}
			<h2
				class="text-muted-foreground border-b pb-1.5 text-xs font-semibold tracking-wider uppercase"
			>
				{m.profile_share_of_residents()}
			</h2>
			<dl>
				{#each headlines as { slug, icon: Icon, label, value } (slug)}
					<div class="flex items-center gap-3 border-b py-2.5">
						<dt class="flex min-w-0 flex-1 items-center gap-3 text-sm">
							<Icon class="text-muted-foreground size-4.5 shrink-0" aria-hidden="true" />
							{label()}
						</dt>
						<dd class="text-xl font-semibold tracking-[-0.01em] tabular-nums">{share(value)}</dd>
					</div>
				{/each}
			</dl>
		{/if}
	{/if}

	<div class="mt-auto flex flex-wrap items-center gap-2 pt-5">
		{#if !pending}
			<CityCardShare {projectId} {name} variant="default" />
			{#if reports?.items?.length}
				<CityReportMenu {reports} />
			{/if}
		{/if}
		<Button
			href={analysisHref}
			variant="outline"
			size="sm"
			class="xl:ml-auto"
			data-role={nextAction ? 'next-action' : undefined}
		>
			{m.profile_open_analysis()}
			<ArrowRight aria-hidden="true" />
		</Button>
	</div>
</section>
