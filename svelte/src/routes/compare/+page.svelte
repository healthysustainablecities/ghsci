<script lang="ts">
	// Compare cities: each chosen project's whole-city figures side by side, one
	// row per measure, from the same city summaries the Overview shows. The chosen
	// projects live in the URL (`?projects=a,b`), so the view reloads and its link
	// opens the same comparison for anyone who can read those projects.
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { Download, Link, Plus, X } from '@lucide/svelte';
	import { toast } from 'svelte-sonner';
	import { cityCompareQuery } from '#lib/api/citySummary.js';
	import { catalogMetricsQuery } from '#lib/api/metrics.js';
	import { projectsQuery } from '#lib/api/queries.js';
	import * as m from '#lib/paraglide/messages.js';
	import { compareCsv, compareSections } from '#lib/components/compare/compare.js';
	import { topicIcon } from '#lib/components/indicators/families.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { projectPath } from '#lib/nav/paths.js';
	import { formatHeadline } from '#lib/utils.js';

	const ids = $derived(
		[...new Set((page.url.searchParams.get('projects') ?? '').split(','))].filter(Boolean)
	);
	const projects = projectsQuery();
	const catalog = catalogMetricsQuery();
	const compare = cityCompareQuery(() => ids);

	const names = $derived(new Map((projects.data ?? []).map((p) => [p.project_id, p.name])));
	const cityNames = $derived(ids.map((id) => names.get(id) ?? 'Unknown project'));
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
		const file = new Blob([compareCsv(sections, cityNames)], { type: 'text/csv' });
		const link = document.createElement('a');
		link.href = URL.createObjectURL(file);
		link.download = 'city-comparison.csv';
		link.click();
		URL.revokeObjectURL(link.href);
	}

	async function copyLink(): Promise<void> {
		try {
			await navigator.clipboard.writeText(page.url.href);
			toast.success('Link copied');
		} catch {
			toast.error('Could not copy the link');
		}
	}
</script>

<svelte:head><title>GHSCI — Compare cities</title></svelte:head>

<div class="mx-auto w-full max-w-6xl space-y-5 px-6 py-10">
	<header class="flex flex-wrap items-start justify-between gap-4">
		<div>
			<h1 class="text-2xl font-semibold tracking-tight">Compare cities</h1>
			<p class="text-muted-foreground mt-1 text-sm">
				Whole-city figures from each project’s latest results.
			</p>
		</div>
		<div class="flex flex-wrap gap-2">
			<DropdownMenu.Root>
				<DropdownMenu.Trigger variant="outline" size="sm" disabled={!others.length}>
					<Plus />
					Add city
				</DropdownMenu.Trigger>
				<DropdownMenu.Content
					align="end"
					sideOffset={6}
					class="bg-popover text-popover-foreground z-50 max-h-80 min-w-[16rem] overflow-y-auto rounded-lg border p-1 shadow-md outline-hidden"
				>
					{#each others as project (project.project_id)}
						<DropdownMenu.Item
							onSelect={() => choose([...ids, project.project_id])}
							class="data-highlighted:bg-accent data-highlighted:text-accent-foreground cursor-pointer rounded-md px-2 py-1.5 text-sm"
						>
							{project.name}
						</DropdownMenu.Item>
					{/each}
				</DropdownMenu.Content>
			</DropdownMenu.Root>
			<Button variant="outline" size="sm" disabled={!sections.length} onclick={exportCsv}>
				<Download />
				Export CSV
			</Button>
			<Button size="sm" disabled={!ids.length} onclick={copyLink}>
				<Link />
				Copy link
			</Button>
		</div>
	</header>

	{#if methods.size > 1}
		<InlineMessage
			variant="warning"
			title="Different methods"
			description="These cities were computed with different methods, so their figures are not directly comparable."
		/>
	{/if}

	{#if !ids.length}
		<p class="text-muted-foreground rounded-xl border border-dashed p-10 text-center text-sm">
			Add a city to start comparing.
		</p>
	{:else if compare.isPending || catalog.isPending}
		<LoadingState message={m.compare_loading()} />
	{:else}
		<div class="bg-card overflow-x-auto rounded-xl border shadow-sm">
			<table
				class="w-full text-sm"
				data-testid="city-comparison"
				aria-label={m.compare_table_label()}
			>
				<thead>
					<tr>
						<th scope="col" class="text-muted-foreground px-4 py-3 text-left text-xs font-medium">
							Measure
						</th>
						{#each ids as id, index (id)}
							<th scope="col" class="min-w-48 px-4 py-3 text-left">
								<div class="flex items-center justify-between gap-2">
									<a href={projectPath(id)} class="truncate font-semibold hover:underline">
										{cityNames[index]}
									</a>
									<button
										type="button"
										aria-label={`Remove ${cityNames[index]}`}
										title={`Remove ${cityNames[index]}`}
										onclick={() => choose(ids.filter((other) => other !== id))}
										class="text-muted-foreground hover:text-accent-foreground hover:bg-accent focus-visible:ring-ring flex size-6 shrink-0 items-center justify-center rounded-md outline-hidden focus-visible:ring-2"
									>
										<X class="size-3.5" />
									</button>
								</div>
							</th>
						{/each}
					</tr>
				</thead>
				{#each sections as section (section.topic)}
					{@const Icon = topicIcon(section.topic)}
					<tbody>
						<tr class="bg-muted/40 border-t">
							<th scope="colgroup" colspan={ids.length + 1} class="px-4 py-2 text-left">
								<span class="flex items-center gap-2 text-xs font-semibold">
									<Icon class="text-muted-foreground size-3.5" aria-hidden="true" />
									{section.label}
								</span>
							</th>
						</tr>
						{#each section.rows as row (row.key)}
							<tr class="border-t">
								<th scope="row" class="px-4 py-2.5 text-left font-normal">
									{row.label}
									<span class="text-muted-foreground block text-xs">{row.unit}</span>
								</th>
								{#each row.values as value, index (ids[index])}
									<td class="px-4 py-2.5">
										{#if value === null}
											<span class="text-muted-foreground" aria-label="No value">—</span>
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
					<tbody>
						<tr>
							<td colspan={ids.length + 1} class="text-muted-foreground px-4 py-8 text-center">
								No whole-city results yet for these cities.
							</td>
						</tr>
					</tbody>
				{/each}
			</table>
		</div>
		<p class="text-muted-foreground text-xs">
			Bold marks the highest share in each row. Bars share one 0–100 scale.
		</p>
	{/if}
</div>
