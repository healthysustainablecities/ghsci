<script lang="ts">
	// Legacy↔modern parity readout: the selected indicator's modern mean vs its
	// legacy-v0 twin's mean, with the delta. Both means are computed client-side
	// from the per-feature value arrays (modern + the twin's values, fetched from
	// the same values endpoint — no new route). The dual histogram lives in
	// DistributionChart; this is the headline numeric comparison.
	let {
		modernValues,
		legacyValues,
		unit = ''
	}: { modernValues: number[]; legacyValues: number[]; unit?: string } = $props();

	function mean(xs: number[]): number {
		const f = xs.filter((v) => Number.isFinite(v));
		return f.length ? f.reduce((a, b) => a + b, 0) / f.length : NaN;
	}

	const mModern = $derived(mean(modernValues));
	const mLegacy = $derived(mean(legacyValues));
	const delta = $derived(mLegacy - mModern);
	const pct = $derived(
		Number.isFinite(mModern) && mModern !== 0 ? (delta / Math.abs(mModern)) * 100 : NaN
	);

	function compact(n: number): string {
		if (!Number.isFinite(n)) return '—';
		const abs = Math.abs(n);
		if (abs !== 0 && abs < 1) return n.toFixed(2);
		if (abs >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, '') + 'M';
		if (abs >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, '') + 'k';
		return Math.round(n).toLocaleString();
	}
	function signed(n: number): string {
		if (!Number.isFinite(n)) return '—';
		return (n > 0 ? '+' : '') + compact(n);
	}
</script>

<div class="bg-card text-card-foreground grid grid-cols-3 gap-2 rounded-xl border p-4 shadow-sm">
	<div>
		<div class="text-muted-foreground text-[10px] tracking-wide uppercase">Modern</div>
		<div class="flex items-baseline gap-1">
			<span class="text-xl font-bold tabular-nums">{compact(mModern)}</span>
			{#if unit}<span class="text-muted-foreground text-[10px]">{unit}</span>{/if}
		</div>
	</div>
	<div>
		<div class="text-muted-foreground text-[10px] tracking-wide uppercase">Legacy v0</div>
		<div class="flex items-baseline gap-1">
			<span class="text-xl font-bold tabular-nums">{compact(mLegacy)}</span>
			{#if unit}<span class="text-muted-foreground text-[10px]">{unit}</span>{/if}
		</div>
	</div>
	<div>
		<div class="text-muted-foreground text-[10px] tracking-wide uppercase">Δ legacy−modern</div>
		<div class="text-xl font-bold tabular-nums">{signed(delta)}</div>
		{#if Number.isFinite(pct)}
			<div class="text-muted-foreground text-[10px] tabular-nums">{signed(pct)}%</div>
		{/if}
	</div>
</div>
