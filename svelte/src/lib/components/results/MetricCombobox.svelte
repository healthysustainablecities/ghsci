<script lang="ts">
	// A ⌘K-style metric selector for the Results explorer. A Popover-anchored
	// Command palette: the trigger shows the active metric; opening reveals a
	// searchable, family-grouped list (reusing the catalog's logical-pair merge +
	// family grouping + icons). Selecting a row switches the map + chart to that
	// indicator. Same selection contract as the former MetricPicker:
	// onSelect(null, null) is the Population (count) home; onSelect(slug,
	// result_set_id) is an indicator. Region-grain (city-mean) indicators are
	// excluded by the caller (they render as scorecards).
	import type { Component } from 'svelte';
	import type { IndicatorListItem } from '$lib/api/indicators';
	import { buildLogicalIndicators, groupByFamily } from '$lib/components/indicators/logical';
	import { Command, Popover } from 'bits-ui';
	import { Search, ChevronsUpDown, Users } from '@lucide/svelte';

	let {
		items,
		selectedSlug,
		onSelect
	}: {
		items: IndicatorListItem[];
		selectedSlug: string | null;
		onSelect: (slug: string | null, resultSetId: string | null) => void;
	} = $props();

	let open = $state(false);

	const groups = $derived(groupByFamily(buildLogicalIndicators(items)));

	// The trigger face label — mirrors the page's metricLabel resolution but kept
	// local so the {items, selectedSlug, onSelect} contract stays identical to the
	// former MetricPicker (no extra prop threaded in).
	const activeLabel = $derived.by(() => {
		if (selectedSlug === null) return 'Population (count)';
		for (const g of groups)
			for (const r of g.rows) if (r.primary.slug === selectedSlug) return r.primary.name;
		return 'Population (count)';
	});

	function choose(slug: string | null, rsid: string | null): void {
		onSelect(slug, rsid);
		open = false;
	}

	// Cmd/Ctrl+K opens the palette globally (the keybinding ships with the
	// component, which only mounts on /results; the listener cleans up on unmount).
	$effect(() => {
		function onKey(e: KeyboardEvent): void {
			if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
				e.preventDefault();
				open = true;
			}
		}
		window.addEventListener('keydown', onKey);
		return () => window.removeEventListener('keydown', onKey);
	});
</script>

<Popover.Root bind:open>
	<Popover.Trigger
		data-testid="metric-trigger"
		class="border-input bg-input/30 hover:bg-accent/40 focus-visible:ring-ring/50 flex w-full items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-left text-sm outline-none focus-visible:ring-[3px]"
	>
		<span class="truncate">{activeLabel}</span>
		<span class="text-muted-foreground flex shrink-0 items-center gap-1.5">
			<kbd class="bg-muted rounded px-1 py-0.5 text-[10px] leading-none">⌘K</kbd>
			<ChevronsUpDown class="size-3.5" />
		</span>
	</Popover.Trigger>

	<Popover.Portal>
		<Popover.Content
			align="start"
			sideOffset={6}
			class="bg-popover text-popover-foreground z-50 w-[var(--bits-floating-anchor-width)] min-w-[280px] overflow-hidden rounded-lg border shadow-md outline-none"
		>
			<Command.Root class="flex max-h-[60vh] flex-col" label="Choose a metric">
				<div class="flex items-center gap-2 border-b px-2.5">
					<Search class="text-muted-foreground size-4 shrink-0" />
					<Command.Input
						data-testid="metric-search"
						placeholder="Search metrics…"
						class="placeholder:text-muted-foreground h-9 w-full bg-transparent text-sm outline-none"
					/>
				</div>

				<Command.List class="overflow-y-auto p-1">
					<Command.Empty class="text-muted-foreground px-2 py-4 text-center text-xs">
						No metric matches.
					</Command.Empty>

					<!-- Population (count) home -->
					<Command.Group>
						<Command.GroupItems>
							<Command.Item
								value="Population count"
								keywords={['population', 'count', 'people']}
								onSelect={() => choose(null, null)}
								class="data-selected:bg-accent data-selected:text-accent-foreground flex cursor-pointer items-center gap-1.5 rounded-md px-2 py-1.5 text-sm"
							>
								<Users class="size-3.5" />
								Population <span class="text-muted-foreground text-xs">(count)</span>
							</Command.Item>
						</Command.GroupItems>
					</Command.Group>

					{#each groups as g (g.key)}
						{@const Icon = g.icon as Component}
						<Command.Group>
							<Command.GroupHeading
								class="text-muted-foreground flex items-center gap-1.5 px-2 pt-2 pb-1 text-[11px] font-semibold tracking-wide uppercase"
							>
								<Icon class="size-3.5" />
								{g.label}
							</Command.GroupHeading>
							<Command.GroupItems>
								{#each g.rows as r (r.key)}
									<Command.Item
										value={r.primary.name}
										keywords={[g.label, r.primary.unit ?? '']}
										onSelect={() => choose(r.primary.slug, r.primary.result_set_id ?? null)}
										class="data-selected:bg-accent data-selected:text-accent-foreground flex cursor-pointer items-center justify-between gap-2 rounded-md px-2 py-1.5 text-sm"
									>
										<span class="truncate">{r.primary.name}</span>
										{#if r.primary.unit}
											<span class="text-muted-foreground shrink-0 text-[10px]"
												>{r.primary.unit}</span
											>
										{/if}
									</Command.Item>
								{/each}
							</Command.GroupItems>
						</Command.Group>
					{/each}
				</Command.List>
			</Command.Root>
		</Popover.Content>
	</Popover.Portal>
</Popover.Root>
