<script lang="ts">
	// Compact map-indicator picker. This is intentionally not a catalog: it shows
	// only the minimum needed to switch the analytical layer and reveals the list
	// on demand, following the combobox pattern used by map viewers.
	import { Check, ChevronsUpDown, Grid2x2, Grid2x2X, Search } from '@lucide/svelte';
	import ExportMenu from '#lib/components/results/ExportMenu.svelte';
	import * as Command from '#lib/components/ui/command/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import { TOUR_ANCHORS } from '#lib/onboarding/tourAnchors.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();
	let open = $state(false);
	let search = $state('');

	// The selector chooses a metric, not a map layer. City-only metrics remain valid
	// choices and are read in the City summary tool; map visibility is offered only
	// when the selected metric actually has a map surface.
	const options = $derived(workspace.metrics);
	// Search the summary as well as the label, so "supermarket", "500 m" or "timetable"
	// find the right row — the words a reader knows are rarely the ones in the title.
	const filtered = $derived.by(() => {
		const query = search.trim().toLowerCase();
		if (!query) return options;
		return options.filter(
			(option) =>
				option.label.toLowerCase().includes(query) || option.summary.toLowerCase().includes(query)
		);
	});
	// Group runs are contiguous because the backend already sorted by topic, so the
	// heading is emitted when the topic changes rather than by re-bucketing here.
	const isFirstOfTopic = (index: number): boolean =>
		index === 0 || filtered[index - 1].topicLabel !== filtered[index].topicLabel;
	const selectedName = $derived(
		options.find((option) => option.key === workspace.selectedFamilyKey)?.label ?? null
	);

	function choose(key: string): void {
		workspace.selectFamily(key);
		open = false;
		search = '';
	}
</script>

<div class="space-y-1.5" data-testid="indicator-selector" data-tour={TOUR_ANCHORS.indicator}>
	<div class="flex items-center justify-between gap-2">
		<span class="text-muted-foreground text-[11px] font-semibold tracking-wide uppercase">
			Select an indicator
		</span>
		<!-- Visibility sits on the section heading, not beside the combobox: the
			 trigger is the full-width control, and squeezing this inside it would
			 compete with the chevron for the same corner. The glyph is the painted
			 surface itself — a cell grid — rather than the generic eye, and it does not
			 collide with the rail's Layers icon for the input-layers panel. -->
		{#if workspace.selectedMetric?.paint}
			<button
				type="button"
				aria-pressed={!workspace.indicatorVisible}
				aria-label={workspace.indicatorVisible ? 'Hide indicator layer' : 'Show indicator layer'}
				title={workspace.indicatorVisible ? 'Hide indicator layer' : 'Show indicator layer'}
				data-testid="indicator-visibility"
				onclick={() => workspace.setIndicatorVisible(!workspace.indicatorVisible)}
				class="text-muted-foreground hover:text-accent-foreground focus-visible:ring-ring -my-1 rounded p-1 transition-colors focus-visible:ring-2 focus-visible:outline-none"
			>
				{#if workspace.indicatorVisible}
					<Grid2x2 class="size-3.5" />
				{:else}
					<Grid2x2X class="size-3.5" />
				{/if}
			</button>
		{/if}
	</div>
	<Popover.Root bind:open>
		<Popover.Trigger
			aria-label="Select indicator"
			class="border-input bg-background hover:bg-accent focus-visible:ring-ring flex h-9 w-full min-w-0 items-center justify-between gap-2 rounded-lg border px-2.5 text-left text-sm outline-none transition-colors focus-visible:ring-2 disabled:cursor-not-allowed disabled:opacity-60"
		>
			<span class="min-w-0 truncate">
				{selectedName ?? 'Select indicator'}
			</span>
			<ChevronsUpDown class="text-muted-foreground size-3.5 shrink-0" />
		</Popover.Trigger>

		<Popover.Content
			align="start"
			sideOffset={6}
			class="bg-popover text-popover-foreground z-50 w-[var(--bits-floating-anchor-width)] min-w-72 overflow-hidden rounded-lg border shadow-md outline-none"
		>
			<Command.Root class="flex max-h-80 flex-col" label="Select indicator" shouldFilter={false}>
				<div class="flex items-center gap-2 border-b px-2.5">
					<Search class="text-muted-foreground size-4 shrink-0" />
					<Command.Input
						bind:value={search}
						placeholder="Search indicators…"
						data-testid="indicator-search"
						class="placeholder:text-muted-foreground h-9 w-full bg-transparent text-sm outline-none"
					/>
				</div>
				<!-- Same shape as the country combobox: Viewport is what the input's
					 `aria-controls` resolves to, and the empty line is the list's sibling
					 because `Command.List` IS the listbox. -->
				<Command.List class="overflow-y-auto">
					<Command.Viewport class="p-1">
						{#each filtered as option, index (option.key)}
							{#if isFirstOfTopic(index)}
								<p
									class="text-muted-foreground px-2 pt-2 pb-1 text-[10px] font-semibold tracking-wide uppercase"
								>
									{option.topicLabel}
								</p>
							{/if}
							<Command.Item
								value={`${option.label} ${option.summary}`}
								onSelect={() => choose(option.key)}
								class="data-selected:bg-accent data-selected:text-accent-foreground flex cursor-pointer items-start gap-2 rounded-md px-2 py-1.5 text-sm"
							>
								<span class="min-w-0 flex-1">
									<span class="block truncate">{option.label}</span>
									<!-- Wraps rather than truncating: the summary is what tells a
											 reader which metric this is, and an ellipsis cuts it exactly
											 where the distinguishing detail sits (the threshold, the
											 source, the service frequency). -->
									<span class="text-muted-foreground block text-[11px] leading-snug text-balance">
										{option.summary}
									</span>
								</span>
								{#if option.key === workspace.selectedFamilyKey}
									<Check class="size-4 shrink-0" />
								{/if}
							</Command.Item>
						{/each}
					</Command.Viewport>
				</Command.List>
				<Command.Empty class="py-5">No indicator matches.</Command.Empty>
			</Command.Root>
		</Popover.Content>
	</Popover.Root>
	{#if workspace.selectedMetric}
		<!-- The plain-language summary, then the unit and the surface it is read at.
			 This is the one place the full sentence lands: the dropdown that also
			 carries it is closed most of the time, and the legend shows the label only. -->
		<p class="text-muted-foreground text-xs">{workspace.selectedMetric.summary}</p>
		<p class="text-muted-foreground text-[11px]">
			{workspace.selectedMetric.paint?.unitLabel ?? workspace.selectedMetric.unitLabel}
			{#if workspace.selectedMetric.paint}
				· {workspace.selectedMetric.paint.grainLabel}
			{:else}
				<!-- The City profile metrics (area, population, intersections) exist at
					 region grain only. Picking one blanks the map, which read as a failure
					 until this said why; the number is in the City summary tool. -->
				· Whole-city figure only, nothing to paint on the map
			{/if}
		</p>
	{/if}
	{#if workspace.selectedItem}
		<ExportMenu
			projectId={workspace.projectId}
			resultSetId={workspace.selectedItem.result_set_id}
		/>
	{/if}
	<!-- While indicators compute, the rail's progress block above says this. -->
	{#if workspace.indicatorStatus === 'updating' && !workspace.indicatorProgress}
		<p class="text-muted-foreground text-[11px]" role="status">
			Updating · showing the last published results
		</p>
	{:else if workspace.indicatorStatus === 'stale'}
		<p class="text-muted-foreground text-[11px]">Results are out of date</p>
	{:else if workspace.indicatorStatus === 'failed'}
		<p class="text-muted-foreground text-[11px]">
			Latest update failed · showing published results
		</p>
	{/if}
</div>
