<script lang="ts">
	import { median } from 'simple-statistics';
	import { compact } from '$lib/utils';

	// A headline scorecard for one metric: the mean as the hero number, with
	// median / min / max / count beneath. Stats are computed here from the
	// per-feature value array the caller passes in — median via `simple-statistics`,
	// the rest inline. Slice 2 adds an inline distribution sparkline; here it's numbers.
	let {
		label,
		caption = '',
		unit = '',
		values
	}: { label: string; caption?: string; unit?: string; values: number[] } = $props();

	// Finite values only — missing / NaN cells are excluded from the summary.
	const stats = $derived.by(() => {
		const xs = values.filter((v) => Number.isFinite(v));
		const n = xs.length;
		if (n === 0) return null;
		let sum = 0;
		let min = Infinity;
		let max = -Infinity;
		for (const v of xs) {
			sum += v;
			if (v < min) min = v;
			if (v > max) max = v;
		}
		return { n, mean: sum / n, median: median(xs), min, max };
	});
</script>

<div class="bg-card text-card-foreground rounded-xl border p-5 shadow-sm">
	<div class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">{label}</div>
	{#if caption}
		<div class="text-muted-foreground/70 text-[11px]">{caption}</div>
	{/if}

	{#if stats}
		<div class="mt-2 flex items-baseline gap-1.5">
			<span class="text-3xl font-bold tabular-nums">{compact(stats.mean)}</span>
			{#if unit}<span class="text-muted-foreground text-sm">{unit}</span>{/if}
			<span class="text-muted-foreground ml-1 text-xs">mean</span>
		</div>
		<dl class="mt-4 grid grid-cols-4 gap-2 text-center">
			<div>
				<dd class="text-sm font-semibold tabular-nums">{compact(stats.median)}</dd>
				<dt class="text-muted-foreground text-[10px] uppercase">median</dt>
			</div>
			<div>
				<dd class="text-sm font-semibold tabular-nums">{compact(stats.min)}</dd>
				<dt class="text-muted-foreground text-[10px] uppercase">min</dt>
			</div>
			<div>
				<dd class="text-sm font-semibold tabular-nums">{compact(stats.max)}</dd>
				<dt class="text-muted-foreground text-[10px] uppercase">max</dt>
			</div>
			<div>
				<dd class="text-sm font-semibold tabular-nums">{stats.n.toLocaleString()}</dd>
				<dt class="text-muted-foreground text-[10px] uppercase">cells</dt>
			</div>
		</dl>
	{:else}
		<p class="text-muted-foreground mt-2 text-sm">No values to summarise.</p>
	{/if}
</div>
