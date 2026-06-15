<script lang="ts">
	// One city-level scorecard: a Family-5 (region-grain) indicator's
	// population-weighted city mean. Region-grain result sets have one row per
	// region (a single-region project → one value), so the values endpoint serves
	// the city mean directly — no aggregate endpoint. Each card runs its own
	// values query (one value), so the panel can show a grid of them.
	import { resultValuesQuery } from '$lib/api/results';
	import type { IndicatorListItem } from '$lib/api/indicators';

	let { projectId, item }: { projectId: string; item: IndicatorListItem } = $props();

	const q = resultValuesQuery(
		() => projectId,
		() => item.result_set_id ?? null
	);

	// The city mean: the single region value (or the mean across regions, the same
	// arithmetic the worker's aggregate uses, if a project ever had more than one).
	const value = $derived.by<number | null>(() => {
		const vals = q.data?.values
			? Object.values(q.data.values).filter((v): v is number => typeof v === 'number')
			: [];
		if (vals.length === 0) return null;
		return vals.reduce((a, b) => a + b, 0) / vals.length;
	});

	function fmt(n: number): string {
		const abs = Math.abs(n);
		if (abs !== 0 && abs < 1) return n.toFixed(2); // 0–1 scores / proportions
		if (abs >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, '') + 'M';
		if (abs >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, '') + 'k';
		return Math.round(n).toLocaleString();
	}
</script>

<div class="bg-card text-card-foreground rounded-lg border p-3">
	<div class="text-muted-foreground truncate text-[11px]" title={item.name}>{item.name}</div>
	{#if value !== null}
		<div class="flex items-baseline gap-1">
			<span class="text-xl font-bold tabular-nums">{fmt(value)}</span>
			{#if item.unit}<span class="text-muted-foreground text-[10px]">{item.unit}</span>{/if}
		</div>
	{:else if q.isPending}
		<div class="text-muted-foreground text-lg">…</div>
	{:else}
		<div class="text-muted-foreground text-lg">—</div>
	{/if}
</div>
