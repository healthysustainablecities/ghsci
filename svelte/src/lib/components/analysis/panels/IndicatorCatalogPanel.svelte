<script lang="ts">
	// Panel: pick the indicator the map paints.
	//
	// The catalog IS the selector — there is no separate picker. Renamed from
	// IndicatorList so the component, the panel label and `data-testid` finally
	// agree; the superseded `analysis/IndicatorCatalog.svelte` is a different,
	// unused component kept for its per-indicator detail markup.
	import { Check, Search } from '@lucide/svelte';
	import { isComputed } from '$lib/components/indicators/logical';
	import type { AnalysisWorkspace } from '$lib/state/analysisWorkspace';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();

	let query = $state('');

	// One row per METRIC (a family collapses its per-grain slugs), matching what the
	// map can actually paint.
	type Row = { key: string; name: string; computed: boolean; grains: number };
	const rows = $derived(
		workspace.catalogGroups.map((g) => ({
			key: g.key,
			label: g.label,
			rows: g.metrics.map((m): Row => ({
				key: m.key,
				name: m.name,
				// Computed when ANY grain has a result — that is what makes the metric
				// selectable, and the readout names the grain actually painted.
				computed: m.members.some((it) => isComputed(it, workspace.live)),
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
				{@const selected = row.key === workspace.selectedFamilyKey}
				<button
					type="button"
					onclick={() => workspace.selectFamily(row.key)}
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
						<span class="text-muted-foreground shrink-0 text-[11px] tabular-nums">{row.grains}</span
						>
					{/if}
				</button>
			{/each}
		</div>
	{/each}

	{#if filtered.length === 0}
		<p class="text-muted-foreground px-1 py-2 text-xs">No indicators match “{query}”.</p>
	{/if}
</div>
