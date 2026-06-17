<script lang="ts">
	// One indicator in the settings editor: a compact summary row (compute
	// checkbox, name, override summary, computed status). It's collapsible to a
	// parameter form ONLY when there's something to edit — i.e. the indicator has
	// parameters. Indicators with no adjustable parameters render as a plain,
	// non-expandable row.
	import { ChevronDown } from '@lucide/svelte';
	import { cn } from '$lib/utils';
	import { projectStore, type IndicatorsCfg } from '$lib/stores/project.svelte';
	import IndicatorComputeCheckbox from './IndicatorComputeCheckbox.svelte';
	import IndicatorParamForm from './IndicatorParamForm.svelte';
	import IndicatorStatusBadge from './IndicatorStatusBadge.svelte';
	import { hasParams } from './indicatorParams';
	import { indicatorState, type LogicalIndicator } from './logical';

	let { row }: { row: LogicalIndicator } = $props();

	let expanded = $state(false);

	const cfg = $derived(
		(projectStore.config.indicators ?? { overrides: {}, disabled: [] }) as IndicatorsCfg
	);
	const overrideCount = $derived(Object.keys(cfg.overrides[row.primary.slug] ?? {}).length);
	const disabled = $derived(cfg.disabled.includes(row.primary.slug));
	const primaryState = $derived(indicatorState(row.primary, null, false));

	// Worth expanding only if there are parameters to edit.
	const expandable = $derived(hasParams(row.primary));
</script>

{#snippet rowBody()}
	<div class="min-w-0 flex-1">
		<div class="flex items-center gap-2">
			<span class="truncate font-medium">{row.primary.name}</span>
		</div>
		<div class="text-muted-foreground font-mono text-xs">{row.primary.slug}</div>
	</div>

	{#if disabled}
		<span class="text-muted-foreground rounded-full border px-2 py-0.5 text-[11px]">
			won't compute
		</span>
	{:else if overrideCount > 0}
		<span
			class="border-primary/30 bg-primary/5 text-primary rounded-full border px-2 py-0.5 text-[11px] font-medium"
		>
			{overrideCount} override{overrideCount === 1 ? '' : 's'}
		</span>
	{/if}
	<IndicatorStatusBadge state={primaryState} />
{/snippet}

<div>
	<div class={cn('flex items-center gap-3 px-4', expandable && 'hover:bg-muted/20')}>
		<IndicatorComputeCheckbox slug={row.primary.slug} />
		{#if expandable}
			<button
				type="button"
				onclick={() => (expanded = !expanded)}
				aria-expanded={expanded}
				class="flex flex-1 items-center gap-3 py-2.5 text-left"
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
			<div class="flex flex-1 items-center gap-3 py-2.5">
				{@render rowBody()}
			</div>
		{/if}
	</div>

	{#if expandable && expanded}
		<div class="space-y-4 px-4 pb-4">
			<IndicatorParamForm item={row.primary} />
		</div>
	{/if}
</div>
