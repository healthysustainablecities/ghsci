<script lang="ts">
	// Compact map-indicator picker. This is intentionally not a catalog: it shows
	// only the minimum needed to switch the analytical layer and reveals the list
	// on demand, following the combobox pattern used by map viewers.
	import { Check, ChevronsUpDown, Grid2x2, Grid2x2X, Search } from '@lucide/svelte';
	import { Command, Popover } from 'bits-ui';
	import { TOUR_ANCHORS } from '$lib/onboarding/tourAnchors';
	import type { AnalysisWorkspace } from '$lib/state/analysisWorkspace';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();
	let open = $state(false);
	let search = $state('');

	type Option = { key: string; name: string; group: string };
	const options = $derived(
		workspace.catalogGroups.flatMap((group) =>
			group.metrics
				.filter((metric) =>
					metric.members.some(
						(item) =>
							item.computed &&
							(item.result_grain === 'grid_cell' || item.result_grain === 'sample_point')
					)
				)
				.map((metric): Option => ({ key: metric.key, name: metric.name, group: group.label }))
		)
	);
	const filtered = $derived.by(() => {
		const query = search.trim().toLowerCase();
		return query ? options.filter((option) => option.name.toLowerCase().includes(query)) : options;
	});
	const selectedName = $derived(
		options.find((option) => option.key === workspace.selectedFamilyKey)?.name ?? null
	);
	const disabled = $derived(workspace.recomputing || options.length === 0);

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
		<button
			type="button"
			aria-pressed={!workspace.indicatorVisible}
			aria-label={workspace.indicatorVisible ? 'Hide indicator layer' : 'Show indicator layer'}
			title={workspace.indicatorVisible ? 'Hide indicator layer' : 'Show indicator layer'}
			data-testid="indicator-visibility"
			onclick={() => workspace.setIndicatorVisible(!workspace.indicatorVisible)}
			class="text-muted-foreground hover:text-foreground focus-visible:ring-ring/50 -my-1 rounded p-1 transition-colors focus-visible:ring-2 focus-visible:outline-none"
		>
			{#if workspace.indicatorVisible}
				<Grid2x2 class="size-3.5" />
			{:else}
				<Grid2x2X class="size-3.5" />
			{/if}
		</button>
	</div>
	<Popover.Root bind:open>
		<Popover.Trigger
			{disabled}
			aria-label="Select indicator"
			class="border-input bg-background hover:bg-accent/40 focus-visible:ring-ring/50 flex h-9 w-full min-w-0 items-center justify-between gap-2 rounded-lg border px-2.5 text-left text-sm outline-none transition-colors focus-visible:ring-2 disabled:cursor-not-allowed disabled:opacity-60"
		>
			<span class="min-w-0 truncate">
				{selectedName ??
					(workspace.recomputing ? 'Indicators unavailable' : 'No indicators available')}
			</span>
			<ChevronsUpDown class="text-muted-foreground size-3.5 shrink-0" />
		</Popover.Trigger>

		<Popover.Portal>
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
					<Command.List class="overflow-y-auto p-1">
						{#if filtered.length === 0}
							<p class="text-muted-foreground px-2 py-5 text-center text-xs">
								No indicator matches.
							</p>
						{:else}
							{#each filtered as option (option.key)}
								<Command.Item
									value={`${option.name} ${option.group}`}
									onSelect={() => choose(option.key)}
									class="data-selected:bg-accent data-selected:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
								>
									<span class="min-w-0 flex-1">
										<span class="block truncate">{option.name}</span>
										<span class="text-muted-foreground block truncate text-[11px]">
											{option.group}
										</span>
									</span>
									{#if option.key === workspace.selectedFamilyKey}
										<Check class="size-4 shrink-0" />
									{/if}
								</Command.Item>
							{/each}
						{/if}
					</Command.List>
				</Command.Root>
			</Popover.Content>
		</Popover.Portal>
	</Popover.Root>
</div>
