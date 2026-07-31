<script lang="ts">
	// ONE list: the catalog IS the selector.
	//
	// The rail used to carry both a ⌘K metric picker AND a full catalog below it —
	// the same information twice, and the catalog was a full-page component
	// (family cards with slugs, units and timestamps inline) crammed into a narrow
	// rail, where it forced the rail to ~1000px and squeezed the map to ZERO width.
	//
	// So: compact rows, search over the same list, and selection paints the map.
	// A row shows what you need to choose between metrics — name, whether it has a
	// result, and how many grains. Slug, unit and timestamp are detail, and live in
	// the summary for the selected metric rather than on every row.
	import { Check, Search } from '@lucide/svelte';
	import { isComputed, type MetricCardGroup } from '$lib/components/indicators/logical';

	let {
		groups,
		selectedKey = null,
		live = null,
		onSelect
	}: {
		groups: MetricCardGroup[];
		selectedKey?: string | null;
		/** Per-slug task status while a run is in flight, so a row being recomputed
		 *  shows pending rather than staying green off the stale listing. */
		live?: Map<string, string> | null;
		onSelect: (key: string) => void;
	} = $props();

	let query = $state('');

	// One row per METRIC (a family collapses its per-grain slugs), matching what the
	// map can actually paint.
	type Row = { key: string; name: string; computed: boolean; grains: number };
	const rows = $derived(
		groups.map((g) => ({
			key: g.key,
			label: g.label,
			rows: g.metrics.map((m): Row => ({
				key: m.key,
				name: m.name,
				// Computed when ANY grain has a result — that is what makes the metric
				// selectable, and the summary names the grain actually painted.
				computed: m.members.some((it) => isComputed(it, live)),
				grains: m.members.length
			}))
		}))
	);
	const filtered = $derived.by(() => {
		const q = query.trim().toLowerCase();
		if (!q) return rows;
		return rows
			.map((g) => ({ ...g, rows: g.rows.filter((r) => r.name.toLowerCase().includes(q)) }))
			.filter((g) => g.rows.length > 0);
	});
	const total = $derived(rows.reduce((n, g) => n + g.rows.length, 0));
	const computed = $derived(rows.reduce((n, g) => n + g.rows.filter((r) => r.computed).length, 0));
</script>

<div class="min-w-0 space-y-2" data-testid="indicator-catalog">
	<!-- No title here: the enclosing section already says "Indicator catalog", and
		 two stacked headers read as a nesting error. The count stays — it is the one
		 thing the header carried that the section name does not. -->
	<div class="relative">
		<Search
			class="text-muted-foreground pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2"
		/>
		<input
			type="search"
			bind:value={query}
			placeholder="Search indicators"
			aria-label="Search indicators"
			data-testid="indicator-search"
			size="1"
			class="border-input bg-background focus-visible:ring-ring/50 h-8 w-full min-w-0 rounded-md border pl-7 text-sm outline-none focus-visible:ring-2"
		/>
		<span
			class="text-muted-foreground pointer-events-none absolute top-1/2 right-2 -translate-y-1/2 text-[11px] tabular-nums"
		>
			{computed}/{total}
		</span>
	</div>

	{#each filtered as group (group.key)}
		<div class="space-y-0.5">
			<h3 class="text-muted-foreground/80 px-1 pt-2 text-[11px] font-medium">{group.label}</h3>
			{#each group.rows as row (row.key)}
				{@const selected = row.key === selectedKey}
				<button
					type="button"
					onclick={() => onSelect(row.key)}
					aria-current={selected ? 'true' : undefined}
					title={row.name}
					class="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm transition-colors {selected
						? 'bg-accent text-accent-foreground font-medium'
						: 'hover:bg-muted/60'}"
				>
					<span class="flex size-3.5 shrink-0 items-center justify-center">
						{#if row.computed}
							<Check class="size-3.5 text-emerald-500" />
						{:else}
							<span class="border-muted-foreground/40 size-2 rounded-full border"></span>
						{/if}
					</span>
					<span class="min-w-0 flex-1 truncate">{row.name}</span>
					{#if row.grains > 1}
						<span class="text-muted-foreground shrink-0 text-[11px] tabular-nums">
							{row.grains}
						</span>
					{/if}
				</button>
			{/each}
		</div>
	{/each}

	{#if filtered.length === 0}
		<p class="text-muted-foreground px-1 py-2 text-xs">No indicators match “{query}”.</p>
	{/if}
</div>
