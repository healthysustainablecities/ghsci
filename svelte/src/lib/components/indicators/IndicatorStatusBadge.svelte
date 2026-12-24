<script lang="ts">
	// One indicator's compute status as a single icon (no text label — the icon +
	// colour carry it; an sr-only label + title keep it accessible and testable).
	// `state` is resolved upstream by indicatorState() so the badge and the counts
	// stay in lockstep.
	import { Check, CircleDashed } from '@lucide/svelte';
	import { cn } from '#lib/utils.js';
	import { conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import type { IndicatorState } from './logical';
	import * as m from '#lib/paraglide/messages.js';

	let { state }: { state: IndicatorState } = $props();

	const meta: Record<IndicatorState, { label: string; cls: string }> = {
		computed: { label: m.indicator_state_computed(), cls: conditionTextClass('ok') },
		idle: { label: m.indicator_state_idle(), cls: 'text-muted-foreground/50' }
	};
</script>

<span class="inline-flex items-center gap-1.5">
	<span
		class={cn('inline-flex items-center', meta[state].cls)}
		title={meta[state].label}
		aria-label={meta[state].label}
	>
		{#if state === 'computed'}
			<Check class="size-4" />
		{:else}
			<CircleDashed class="size-4" />
		{/if}
		<span class="sr-only">{meta[state].label}</span>
	</span>
</span>
