<script lang="ts">
	// Compare cities: each chosen project's whole-city figures side by side, one
	// row per measure, from the same city summaries the Overview shows. The chosen
	// projects live in the URL (`?projects=a,b`), so the view reloads and its link
	// opens the same comparison for anyone who can read those projects.
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { Download, Link, Plus, X } from '@lucide/svelte';
	import { saveFile } from '#lib/saveFile.js';
	import { cityCompareQuery } from '#lib/api/citySummary.js';
	import { catalogMetricsQuery } from '#lib/api/metrics.js';
	import { projectsQuery } from '#lib/api/queries.js';
	import * as m from '#lib/paraglide/messages.js';
	import { compareCsv, compareSections } from '#lib/components/compare/compare.js';
	import { topicIcon } from '#lib/components/indicators/families.js';
	import { BAND } from '#lib/components/indicators/listStyles.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card } from '#lib/components/ui/card/index.js';
	import { CopyButton } from '#lib/components/ui/copy-button/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { QueryState } from '#lib/components/ui/query-state/index.js';
	import { projectPath } from '#lib/nav/paths.js';
	import { formatHeadline } from '#lib/utils.js';

	const ids = $derived(
		[...new Set((page.url.searchParams.get('projects') ?? '').split(','))].filter(Boolean)
	);
	const projects = projectsQuery();
	const catalog = catalogMetricsQuery();
	const compare = cityCompareQuery(() => ids);

	const names = $derived(new Map((projects.data ?? []).map((p) => [p.project_id, p.name])));
	const cityNames = $derived(ids.map((id) => names.get(id) ?? m.compare_unknown_project()));
	// Without the project list no city can be named, so it is waited for like the figures.
	const reads = $derived(ids.length ? [projects, catalog, compare] : [projects]);
	const unanswered = $derived(reads.filter((read) => read.isPending));
	const failed = $derived(reads.filter((read) => read.isLoadingError));
	const others = $derived((projects.data ?? []).filter((p) => !ids.includes(p.project_id)));
	// Across projects, so no project's choices apply: the code defaults do.
	const shownByDefault = $derived(
		(catalog.data?.items ?? []).filter((metric) => metric.default_display !== 'hidden')
	);
	const sections = $derived(compareSections(shownByDefault, compare.data ?? []));
	const methods = $derived(
		new Set((compare.data ?? []).map((summary) => summary?.methodology).filter(Boolean))
	);

	const percent = (value: number) => `${Math.min(100, Math.max(0, value))}%`;

	function choose(next: string[]): void {
		const url = new URL(page.url.href);
		if (next.length) url.searchParams.set('projects', next.join(','));
		else url.searchParams.delete('projects');
		void goto(url, { replace: true, reset: false });
	}

	function exportCsv(): void {
		const csv = compareCsv(sections, cityNames);
		saveFile(new Blob([csv], { type: 'text/csv' }), 'city-comparison.csv');
	}
</script>

<svelte:head><title>{m.compare_page_title()}</title></svelte:head>

<div class="mx-auto w-full max-w-6xl space-y-5 px-6 py-10">
	<header class="flex flex-wrap items-start justify-between gap-4">
		<div>
			<h1 class="text-2xl font-semibold tracking-tight">{m.compare_title()}</h1>
			<p class="text-muted-foreground mt-1 text-sm">
				{m.compare_description()}
			</p>
		</div>
		<div class="flex flex-wrap gap-2">
			<DropdownMenu.Root>
				<DropdownMenu.Trigger variant="outline" size="sm" disabled={!others.length}>
					<Plus />
					{m.compare_add()}
				</DropdownMenu.Trigger>
				<DropdownMenu.Content>
					{#each others as project (project.project_id)}
						<DropdownMenu.Item onSelect={() => choose([...ids, project.project_id])}>
							{project.name}
						</DropdownMenu.Item>
					{/each}
				</DropdownMenu.Content>
			</DropdownMenu.Root>
			<Button variant="outline" size="sm" disabled={!sections.length} onclick={exportCsv}>
				<Download />
				{m.compare_snapshots_export()}
			</Button>
			<CopyButton variant="default" disabled={!ids.length} text={() => page.url.href}>
				<Link />
				{m.compare_copy_link()}
			</CopyButton>
		</div>
	</header>

	{#if methods.size > 1}
		<InlineMessage
			variant="warning"
			title={m.compare_methods_title()}
			description={m.compare_methods_body()}
		/>
	{/if}

	<QueryState
		loading={unanswered.length > 0}
		loadingMessage={m.compare_loading()}
		failed={failed.length > 0 && m.compare_failed()}
		onretry={() => failed.forEach((read) => void read.refetch())}
		empty={!ids.length}
	>
		{#snippet emptyState()}
			<p class="text-muted-foreground rounded-xl border border-dashed p-10 text-center text-sm">
				{m.compare_empty()}
			</p>
		{/snippet}
		<Card as="div" class="overflow-x-auto p-0">
			<table
				class="w-full text-sm"
				data-testid="city-comparison"
				aria-label={m.compare_table_label()}
			>
				<thead>
					<tr>
						<th scope="col" class="text-muted-foreground px-4 py-3 text-left text-xs font-medium">
							{m.compare_snapshots_measure()}
						</th>
						{#each ids as id, index (id)}
							<th scope="col" class="min-w-48 px-4 py-3 text-left">
								<div class="flex items-center justify-between gap-2">
									<a href={projectPath(id)} class="truncate font-semibold hover:underline">
										{cityNames[index]}
									</a>
									<Button
										variant="ghost"
										size="icon-sm"
										class="text-muted-foreground"
										aria-label={m.gtfs_remove_named({ name: cityNames[index] })}
										title={m.gtfs_remove_named({ name: cityNames[index] })}
										onclick={() => choose(ids.filter((other) => other !== id))}
									>
										<X />
									</Button>
								</div>
								{#if compare.data?.[index] === null}
									<p class="text-destructive text-xs font-normal">
										{m.compare_unread()}
										<Button
											variant="link"
											size="xs"
											disabled={compare.isFetching}
											onclick={() => void compare.refetch()}
										>
											{m.try_again()}
										</Button>
									</p>
								{/if}
							</th>
						{/each}
					</tr>
				</thead>
				{#each sections as section (section.topic)}
					{const Icon = $derived(topicIcon(section.topic))}
					<tbody>
						<tr class="border-t">
							<th scope="colgroup" colspan={ids.length + 1} class="px-4 py-2 text-left">
								<span class="flex items-center gap-2 font-semibold">
									<Icon class="text-muted-foreground size-3.5" aria-hidden="true" />
									{section.label}
								</span>
							</th>
						</tr>
						{#each section.rows as row, position (row.key)}
							{#if row.group && row.group !== section.rows[position - 1]?.group}
								<tr>
									<th scope="colgroup" colspan={ids.length + 1} class="p-0">
										<span class={[BAND, 'px-4']}>{row.group}</span>
									</th>
								</tr>
							{/if}
							<tr class="border-t">
								<th scope="row" class="px-4 py-2.5 text-left font-normal">
									{row.shortLabel}
									<span class="text-muted-foreground block text-xs">{row.unit}</span>
								</th>
								{#each row.values as value, index (ids[index])}
									<td class="px-4 py-2.5">
										{#if value === null}
											<span class="text-muted-foreground" aria-label={m.compare_no_value()}>—</span>
										{:else}
											<div class="flex items-center gap-2">
												<span
													class={[
														'w-12 shrink-0 tabular-nums',
														index === row.best && 'font-semibold'
													]}
												>
													{formatHeadline(value, row.unit)}{row.share ? '%' : ''}
												</span>
												{#if row.share}
													<span class="bg-muted h-1.5 flex-1 overflow-hidden rounded-full">
														<span
															class="bg-muted-foreground/45 block h-full rounded-full"
															style:width={percent(value)}
														></span>
													</span>
												{/if}
											</div>
										{/if}
									</td>
								{/each}
							</tr>
						{/each}
					</tbody>
				{:else}
					{#if compare.data?.some(Boolean)}
						<tbody>
							<tr>
								<td colspan={ids.length + 1} class="text-muted-foreground px-4 py-8 text-center">
									{m.compare_no_results()}
								</td>
							</tr>
						</tbody>
					{/if}
				{/each}
			</table>
		</Card>
		{#if sections.length}
			<p class="text-muted-foreground text-xs">{m.compare_legend()}</p>
		{/if}
	</QueryState>
</div>
