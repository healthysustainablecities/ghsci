<script lang="ts">
	// One comparison row: our region (city) value for an indicator vs a pasted
	// legacy value. Each row runs its own values query (region grain = one value),
	// mirroring CityScorecard — a child is required because createQuery can't be
	// called inside an {#each}. Route-local (deleted with the temp page).
	import { resultValuesQuery } from '$lib/api/results';
	import type { IndicatorListItem } from '$lib/api/indicators';
	import { LEGACY_VALUES, pctDelta } from './legacy';

	let {
		projectId,
		item,
		threshold
	}: {
		projectId: string;
		item: IndicatorListItem;
		threshold: number;
	} = $props();

	const q = resultValuesQuery(
		() => projectId,
		() => item.result_set_id ?? null
	);

	// The city value: single region row, or the mean across regions (the same
	// arithmetic the worker's region aggregate uses) if a project had more than one.
	const ours = $derived.by<number | null>(() => {
		const vals = q.data?.values
			? Object.values(q.data.values).filter(
					(v): v is number => typeof v === 'number' && Number.isFinite(v)
				)
			: [];
		if (vals.length === 0) return null;
		return vals.reduce((a, b) => a + b, 0) / vals.length;
	});

	const legacyValue = $derived(LEGACY_VALUES[item.slug] ?? null);
	const delta = $derived(
		ours !== null && legacyValue !== null ? pctDelta(ours, legacyValue) : null
	);
	const flagged = $derived(delta !== null && Math.abs(delta) > threshold);

	function num(n: number | null): string {
		return n === null ? '—' : n.toLocaleString(undefined, { maximumFractionDigits: 4 });
	}
	function pct(n: number | null): string {
		if (n === null) return '';
		const s = n.toLocaleString(undefined, { maximumFractionDigits: 2 });
		return n > 0 ? `+${s}%` : `${s}%`;
	}
</script>

<tr class={flagged ? 'bg-amber-50 dark:bg-amber-950/30' : ''}>
	<td class="px-3 py-1.5 font-mono text-xs">{item.slug}</td>
	<td class="text-muted-foreground px-3 py-1.5 text-xs">{item.name}</td>
	<td class="px-3 py-1.5 text-right tabular-nums">
		{#if !item.result_set_id}<span class="text-muted-foreground" title="Not computed yet">—</span>
		{:else if q.isPending}<span class="text-muted-foreground">…</span>
		{:else}{num(ours)}{/if}
	</td>
	<td class="text-muted-foreground px-3 py-1.5 text-right text-xs">{item.unit ?? ''}</td>
	<td class="px-3 py-1.5 text-right tabular-nums">{num(legacyValue)}</td>
	<td class="px-3 py-1.5 text-right tabular-nums" class:text-amber-600={flagged}>{pct(delta)}</td>
	<td class="px-2 py-1.5 text-center">{flagged ? '⚠' : ''}</td>
</tr>
