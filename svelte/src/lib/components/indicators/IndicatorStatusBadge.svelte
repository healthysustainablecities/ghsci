<script lang="ts">
	// One indicator's compute status as a single icon (no text label — the icon +
	// colour carry it; an sr-only label + title keep it accessible and testable).
	// `state` is resolved upstream by indicatorState() so the badge and the counts
	// stay in lockstep. `prefix` labels the icon in parity-compare mode.
	import { Check, Clock, CircleX, CircleDashed } from '@lucide/svelte';
	import { Spinner } from '$lib/components/ui/spinner';
	import { cn } from '$lib/utils';
	import type { IndicatorState } from './logical';

	let { state, prefix }: { state: IndicatorState; prefix?: string } = $props();

	const meta: Record<IndicatorState, { label: string; cls: string }> = {
		computed: { label: 'Computed', cls: 'text-emerald-600 dark:text-emerald-400' },
		running: { label: 'Running', cls: 'text-amber-600 dark:text-amber-400' },
		pending: { label: 'Pending', cls: 'text-amber-600/60 dark:text-amber-400/60' },
		failed: { label: 'Failed', cls: 'text-destructive' },
		idle: { label: 'Not computed', cls: 'text-muted-foreground/50' }
	};
</script>

<span class="inline-flex items-center gap-1.5">
	{#if prefix}
		<span class="text-muted-foreground w-12 shrink-0 text-[11px] font-medium">{prefix}</span>
	{/if}
	<span
		class={cn('inline-flex items-center', meta[state].cls)}
		title={meta[state].label}
		aria-label={meta[state].label}
	>
		{#if state === 'computed'}
			<Check class="size-4" />
		{:else if state === 'running'}
			<Spinner class="size-4" aria-hidden="true" />
		{:else if state === 'pending'}
			<Clock class="size-4" />
		{:else if state === 'failed'}
			<CircleX class="size-4" />
		{:else}
			<CircleDashed class="size-4" />
		{/if}
		<span class="sr-only">{meta[state].label}</span>
	</span>
</span>
