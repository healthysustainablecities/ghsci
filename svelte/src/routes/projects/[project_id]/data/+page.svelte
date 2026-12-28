<script lang="ts">
	// Data: the sources behind the city's results, one row each. A row opens on how to
	// cite the source and on the facts of the copy that was read. A fact nobody
	// recorded is left out. Below, the snapshots saved of the city.
	import { goto } from '$app/navigation';
	import { ChevronRight, Copy, ExternalLink } from '@lucide/svelte';
	import { onDestroy } from 'svelte';
	import { SvelteSet } from 'svelte/reactivity';
	import { toast } from 'svelte-sonner';
	import * as m from '#lib/paraglide/messages.js';
	import { analysisStateQuery } from '#lib/api/analysis.js';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { projectSourcesQuery, type DataSource } from '#lib/api/sources.js';
	import CitySnapshots from '#lib/components/project/CitySnapshots.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { projectPath } from '#lib/nav/paths.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { cn, formatBytes, formatCalendarDate, formatDate, formatNumber } from '#lib/utils.js';

	const listing = projectSourcesQuery(() => projectStore.id);
	const failure = lastFailure(listing);
	const sources = $derived(listing.data?.sources ?? []);

	// Without data there is no link to this page; its address leads to the Overview.
	const empty = $derived(!!listing.data && !listing.data.prepared_at && !listing.isFetching);
	$effect(() => {
		if (empty) void goto(projectPath(projectStore.id), { replaceState: true });
	});

	const analysis = analysisStateQuery(() => projectStore.id);
	const changedSince = $derived(
		analysis.data?.map_layers.reason_codes?.some((code) =>
			['settings_changed', 'region_changed'].includes(code)
		)
	);

	const TOPICS: Record<string, () => string> = {
		city_profile: m.data_topic_city_profile,
		access: m.data_topic_access,
		walkability: m.data_topic_walkability,
		density: m.data_topic_density,
		green_space: m.data_topic_green_space,
		urban_heat: m.data_topic_urban_heat
	};
	function usedFor(source: DataSource): string {
		const text = source.topics.map((topic) => TOPICS[topic]?.() ?? topic).join(', ');
		return text.charAt(0).toUpperCase() + text.slice(1);
	}

	function period({ describes, projection, hot_season }: DataSource['periods'][number]): string {
		// a year, a day, or the first and last of several
		const when = describes.split('/').map(formatCalendarDate).join(' – ');
		if (hot_season) return m.data_hot_season({ period: when });
		return projection ? m.snapshots_projection({ year: when }) : when;
	}

	function resolution(metres: number): string {
		return metres >= 1000 ? `${formatNumber(metres / 1000)} km` : `${formatNumber(metres)} m`;
	}

	function fileFacts({ format, size_bytes }: DataSource['files'][number]): string {
		return [format, size_bytes != null && formatBytes(size_bytes)].filter(Boolean).join(', ');
	}

	// By place in the list: two timetables may have one name.
	const open = new SvelteSet<number>();
	function toggle(index: number) {
		if (!open.delete(index)) open.add(index);
	}

	const citation = ({ citations, credit }: DataSource) =>
		[...citations, credit].filter(Boolean).join('\n');

	let copied = $state<number | 'all' | null>(null);
	let forget: ReturnType<typeof setTimeout> | undefined;
	onDestroy(() => clearTimeout(forget));
	async function copy(what: number | 'all') {
		const text =
			what === 'all' ? sources.map(citation).filter(Boolean).join('\n\n') : citation(sources[what]);
		try {
			await navigator.clipboard.writeText(text);
		} catch {
			toast.error(m.data_copy_failed());
			return;
		}
		copied = what;
		clearTimeout(forget);
		forget = setTimeout(() => (copied = null), 1500);
	}

	const COLUMNS =
		'grid grid-cols-2 gap-x-5 px-4 md:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)_minmax(0,0.62fr)] md:items-center';
	/** Under the name of its row, past the chevron. */
	const INDENT = 'pl-6';
</script>

{#snippet copyButton(what: number | 'all', label: string)}
	<!-- Both words hold their room, so that the button keeps its size. -->
	<Button variant="outline" onclick={() => copy(what)}>
		<Copy aria-hidden="true" />
		<span class="grid">
			<span class={cn('col-start-1 row-start-1', copied === what && 'invisible')}>{label}</span>
			<span class={cn('col-start-1 row-start-1', copied !== what && 'invisible')}>
				{m.data_copied()}
			</span>
		</span>
	</Button>
{/snippet}

{#snippet away(href: string, text: string)}
	<a
		{href}
		target="_blank"
		rel="noopener noreferrer"
		class="touch-area underline underline-offset-2 hover:no-underline"
	>
		{text}
	</a>
{/snippet}

{#snippet fact(label: string, values: (string | null | undefined | false)[])}
	{@const known = values.filter(Boolean)}
	{#if known.length}
		<dt class="text-muted-foreground">{label}</dt>
		<dd class="min-w-0 break-words">
			{#each known as value, i (i)}<div>{value}</div>{/each}
		</dd>
	{/if}
{/snippet}

{#snippet details(source: DataSource, index: number)}
	<div class="grid gap-x-10 gap-y-5 pt-1 pr-4 pb-5 pl-10 text-sm md:grid-cols-[1.15fr_1fr]">
		{#if citation(source) || source.page_url}
			<div class="min-w-0 space-y-3">
				{#if source.citations.length}
					<div class="space-y-1">
						<h2 class="text-muted-foreground">{m.data_cite()}</h2>
						{#each source.citations as line, i (i)}<p class="break-words">{line}</p>{/each}
					</div>
				{/if}
				{#if source.credit}
					<div class="space-y-1">
						<h2 class="text-muted-foreground">{m.data_credit()}</h2>
						<p class="break-words">{source.credit}</p>
					</div>
				{/if}
				<div class="flex flex-wrap gap-2">
					{#if citation(source)}{@render copyButton(index, m.data_copy())}{/if}
					{#if source.page_url}
						<Button
							variant="outline"
							href={source.page_url}
							target="_blank"
							rel="noopener noreferrer"
						>
							<ExternalLink aria-hidden="true" />
							{source.paper ? m.data_paper() : m.data_page()}
						</Button>
					{/if}
				</div>
			</div>
		{/if}
		<dl class="grid h-fit grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-1.5">
			{@render fact(m.data_fact_publisher(), [source.publisher])}
			{@render fact(m.data_fact_period(), source.periods.map(period))}
			{@render fact(m.data_fact_through(), [source.read_through])}
			{@render fact(m.data_fact_release(), [source.release])}
			{@render fact(m.data_fact_resolution(), [
				!!source.resolution_m && resolution(source.resolution_m)
			])}
			{@render fact(m.data_fact_retrieved(), [
				source.retrieved_at && formatDate(source.retrieved_at)
			])}
			{@render fact(m.data_fact_size(), [
				!!source.scenes && m.snapshots_scenes({ count: source.scenes })
			])}
			{#if source.files.length}
				<dt class="text-muted-foreground">{m.data_fact_file()}</dt>
				<dd class="min-w-0 space-y-2">
					{#each source.files as file, i (i)}
						<div>
							{#if file.name}<div class="break-all">{file.name}</div>{/if}
							{#if fileFacts(file)}<div>{fileFacts(file)}</div>{/if}
							{#if file.sha256}
								<div class="text-muted-foreground text-xs break-all">
									{m.data_checksum({ checksum: file.sha256 })}
								</div>
							{/if}
						</div>
					{/each}
				</dd>
			{/if}
			{@render fact(m.data_fact_crs(), [source.crs])}
			{#if source.licences.length}
				<dt class="text-muted-foreground">{m.data_licence()}</dt>
				<dd class="min-w-0 space-y-1.5 break-words">
					{#each source.licences as { name, url }, i (i)}
						<div>
							{#if url}{@render away(url, name)}{:else}{name}{/if}
						</div>
					{/each}
				</dd>
			{/if}
		</dl>
	</div>
{/snippet}

<svelte:head><title>{m.data_page_title()}</title></svelte:head>

<div class="mx-auto flex max-w-6xl flex-col gap-6 px-4 py-8 sm:px-6">
	<header class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<h1 class="text-2xl font-semibold tracking-tight">{m.topbar_data()}</h1>
			{#if sources.length}
				<p class="text-muted-foreground mt-1 text-sm">{m.data_lead({ count: sources.length })}</p>
			{/if}
		</div>
		{#if sources.length}{@render copyButton('all', m.data_copy_all())}{/if}
	</header>
	<p class="sr-only" role="status">{copied === null ? '' : m.data_copied()}</p>

	{#if listing.data?.prepared_at}
		{#if changedSince && sources.length}
			<p class="rounded-lg border px-4 py-2.5 text-sm">{m.data_changed_since()}</p>
		{/if}
		{#if !listing.data.sources}
			<InlineMessage
				title={m.data_unrecorded()}
				description={m.data_unrecorded_hint()}
				actionHref={projectPath(projectStore.id, 'analysis')}
				actionLabel={m.topbar_analysis()}
			/>
		{:else}
			<div class="bg-card rounded-lg border text-sm" role="table" aria-label={m.topbar_data()}>
				<div role="rowgroup" class="max-md:sr-only">
					<div role="row" class={cn(COLUMNS, 'text-muted-foreground py-2')}>
						<span role="columnheader" class={INDENT}>{m.data_source()}</span>
						<span role="columnheader">{m.data_used_for()}</span>
						<span role="columnheader">{m.data_licence()}</span>
					</div>
				</div>
				{#each sources as source, index (index)}
					{@const shown = open.has(index)}
					<div role="rowgroup" class={cn('border-t', index === 0 && 'max-md:border-t-0')}>
						<!-- The button covers its row, so all of it opens the row. -->
						<div role="row" class={cn(COLUMNS, 'hover:bg-accent/50 relative py-3')}>
							<div role="cell" class="max-md:col-span-2">
								<button
									type="button"
									aria-expanded={shown}
									aria-controls={shown ? `source-${index}` : undefined}
									onclick={() => toggle(index)}
									class="focus-visible:after:ring-ring flex w-full items-center gap-2 text-left font-medium outline-hidden after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-inset max-md:min-h-8"
								>
									<ChevronRight
										class={cn(
											'text-muted-foreground size-4 shrink-0 transition-transform motion-reduce:transition-none',
											shown && 'rotate-90'
										)}
										aria-hidden="true"
									/>
									<span class="min-w-0 break-words">{source.name}</span>
								</button>
							</div>
							<div role="cell" class="max-md:pl-6">
								<span class="text-muted-foreground block text-xs md:hidden" aria-hidden="true">
									{m.data_used_for()}
								</span>
								{usedFor(source)}
							</div>
							<div role="cell" class="max-md:pl-6">
								{#if source.licences.length}
									<span class="text-muted-foreground block text-xs md:hidden" aria-hidden="true">
										{m.data_licence()}
									</span>
									{source.licences.map(({ name }) => name).join(', ')}
								{/if}
							</div>
						</div>
						{#if shown}
							<div role="row" id="source-{index}">
								<div role="cell" aria-colspan={3}>{@render details(source, index)}</div>
							</div>
						{/if}
					</div>
				{/each}
			</div>
		{/if}
		<CitySnapshots projectId={projectStore.id} />
	{:else if failure.current}
		<InlineMessage
			variant="error"
			title={m.data_failed()}
			description={m.data_failed_hint()}
			actionLabel={m.try_again()}
			onAction={() => void listing.refetch()}
		/>
	{:else if !empty}
		<LoadingState size="inline" message={m.data_loading()} />
	{/if}
</div>
