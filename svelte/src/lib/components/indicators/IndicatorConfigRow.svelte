<script lang="ts">
	// One indicator in the settings editor: a compact summary row (name, override
	// summary, computed status). Whether it is computed is chosen per published
	// metric above (MetricDisplayList). It's collapsible to a
	// parameter form ONLY when there's something to edit — i.e. the indicator has
	// parameters. Indicators with no adjustable parameters render as a plain,
	// non-expandable row.
	import { ChevronDown } from '@lucide/svelte';
	import { cn } from '#lib/utils.js';
	import { projectStore, type IndicatorsCfg } from '#lib/stores/project.svelte.js';
	import IndicatorParamForm from './IndicatorParamForm.svelte';
	import IndicatorStatusBadge from './IndicatorStatusBadge.svelte';
	import { hasParams } from './indicatorParams';
	import { indicatorState } from './logical';
	import type { IndicatorListItem } from '#lib/api/indicators.js';
	import * as m from '#lib/paraglide/messages.js';

	let { row }: { row: IndicatorListItem } = $props();

	let expanded = $state(false);

	const cfg = $derived(
		(projectStore.config.indicators ?? { overrides: {}, display: {} }) as IndicatorsCfg
	);
	const overrideCount = $derived(Object.keys(cfg.overrides[row.slug] ?? {}).length);
	const primaryState = $derived(indicatorState(row));

	// Worth expanding only if there are parameters to edit.
	const expandable = $derived(hasParams(row));
</script>

{#snippet rowBody()}
	<div class="min-w-0 flex-1">
		<div class="flex items-center gap-2">
			<span class="truncate font-medium">{row.name}</span>
		</div>
		<div class="text-muted-foreground truncate font-mono text-xs">{row.slug}</div>
	</div>

	{#if overrideCount > 0}
		<span
			class="border-primary/30 bg-primary/5 text-primary rounded-full border px-2 py-0.5 text-2xs font-medium"
		>
			{m.indicator_overrides({ count: overrideCount })}
		</span>
	{/if}
	<IndicatorStatusBadge state={primaryState} />
{/snippet}

<div>
	<div class={cn('flex items-center gap-3 px-4', expandable && 'hover:bg-accent')}>
		{#if expandable}
			<button
				type="button"
				onclick={() => (expanded = !expanded)}
				aria-expanded={expanded}
				class="flex min-w-0 flex-1 items-center gap-3 py-2.5 text-left"
			>
				{@render rowBody()}
				<ChevronDown
					class={cn(
						'text-muted-foreground size-4 shrink-0 transition-transform',
						!expanded && '-rotate-90'
					)}
				/>
			</button>
		{:else}
			<div class="flex min-w-0 flex-1 items-center gap-3 py-2.5">
				{@render rowBody()}
			</div>
		{/if}
	</div>

	{#if expandable && expanded}
		<div class="space-y-4 px-4 pb-4">
			<IndicatorParamForm item={row} />
		</div>
	{/if}
</div>
