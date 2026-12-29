<script lang="ts">
	// Where an indicator is chosen: the published metrics as a searchable list, in topics
	// that fold.
	//
	// While a run computes the set it previews what is coming, under the same headings,
	// as plain text: nothing here can be opened yet, so nothing looks openable.
	// Progress stays one line; the step-by-step view is the run panel's, and repeating
	// it here would say everything twice. Once the set publishes the list takes over,
	// and a click maps one.
	import IndicatorList from './IndicatorList.svelte';
	import { BAND } from '#lib/components/indicators/listStyles.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import { TOUR_ANCHORS } from '#lib/onboarding/tourAnchors.js';
	import * as msg from '#lib/paraglide/messages.js';

	let {
		workspace,
		marks,
		muted = false
	}: {
		workspace: AnalysisWorkspace;
		/** Out-of-date and failed indicators, by metric key. */
		marks?: ReadonlyMap<string, 'stale' | 'failed'>;
		/** The run cannot start: the list is shown, greyed. */
		muted?: boolean;
	} = $props();

	/** What stands in for the list while nothing is published. */
	const coming = $derived.by(() => {
		if (workspace.metrics.length) return null;
		if (workspace.indicatorProgress) return 'computing';
		if (workspace.pendingPhases.includes('indicator_computation')) return 'preparing';
		return workspace.upcomingTopics.length ? 'preview' : null;
	});
</script>

{#snippet preview(label: string, dim: boolean)}
	<div role="group" aria-label={label} class={['-mx-3', dim && 'opacity-60']}>
		{#each workspace.upcomingTopics as topic (topic.topic)}
			<section class="border-b pb-1">
				<h2 class="flex min-h-9 items-center px-3 text-sm font-semibold">{topic.label}</h2>
				{#each topic.groups as group (group.group)}
					{#if group.label}<h3 class={[BAND, 'px-3']}>{group.label}</h3>{/if}
					<ul>
						{#each group.items as metric (metric.key)}
							<li class="px-3 py-1.5 text-sm leading-tight">{metric.shortLabel}</li>
						{/each}
					</ul>
				{/each}
			</section>
		{/each}
	</div>
{/snippet}

{#snippet working(title: string, hint: string)}
	<div class="space-y-1">
		<div class="flex items-center gap-2 text-sm">
			<Spinner class={`size-3.5 ${conditionTextClass('busy')}`} aria-hidden="true" />
			<span class="font-medium">{title}</span>
		</div>
		<p class="text-muted-foreground text-2xs">{hint}</p>
	</div>
{/snippet}

<div
	class={['flex min-h-0 min-w-0 flex-1 flex-col', coming && 'space-y-3 overflow-y-auto p-3']}
	data-testid="indicators-panel"
	data-tour={TOUR_ANCHORS.indicator}
>
	{#if coming === 'computing'}
		<!-- No tally here: the run's status counts the steps. -->
		{@render working(msg.analysis_computing(), msg.analysis_computing_hint())}
		{@render preview(msg.analysis_computing_label(), false)}
	{:else if coming === 'preparing'}
		<!-- A run that will compute them, still preparing the data they read. -->
		{@render working(msg.analysis_preparing_data(), msg.analysis_preparing_data_hint())}
	{:else if coming === 'preview'}
		<!-- Nothing published and nothing computing (never run, setup incomplete):
			 the catalog, greyed, so the reader sees what a run would give them. -->
		<p class="text-muted-foreground text-2xs">{msg.analysis_preview_hint()}</p>
		{@render preview(msg.analysis_preview_label(), true)}
	{:else}
		<IndicatorList {workspace} {marks} {muted} />
	{/if}
</div>
