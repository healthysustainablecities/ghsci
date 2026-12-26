<script lang="ts">
	// Where an indicator is chosen: the published metrics as a compact searchable
	// list, grouped by topic.
	//
	// While a run computes the set it previews what is coming — each topic and how
	// many metrics it will offer — as plain rows: nothing here can be opened yet,
	// so nothing looks openable. Progress stays one line; the step-by-step view is
	// the run panel's, and repeating it here would say everything twice.
	// Once the set publishes the list takes over, and a click maps one.
	import IndicatorList from './IndicatorList.svelte';
	import { topicIcon } from '#lib/components/indicators/families.js';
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
</script>

<!-- Each topic and how many metrics it offers: plain compact rows, like the
	 list they turn into, with nothing to open. -->
{#snippet topicRows(label: string, dim: boolean)}
	<ul class={['space-y-0.5', dim && 'opacity-60']} aria-label={label}>
		{#each workspace.upcomingTopics as topic (topic.topic)}
			{@const Icon = topicIcon(topic.topic)}
			<li class="flex items-center gap-2 px-2 py-1.5 text-sm">
				<Icon class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
				<span class="min-w-0 flex-1 truncate">{topic.label}</span>
				<span class="text-muted-foreground text-xs tabular-nums">{topic.count}</span>
			</li>
		{/each}
	</ul>
{/snippet}

<div class="min-w-0 space-y-3" data-testid="indicators-panel" data-tour={TOUR_ANCHORS.indicator}>
	{#if workspace.indicatorProgress && !workspace.metrics.length}
		<!-- No tally here: the run's status counts the steps. -->
		<div class="space-y-1">
			<div class="flex items-center gap-2 text-sm">
				<Spinner class={`size-3.5 ${conditionTextClass('busy')}`} aria-hidden="true" />
				<span class="font-medium">Computing</span>
			</div>
			<p class="text-muted-foreground text-2xs">These open on the map when all are computed.</p>
		</div>
		{@render topicRows('Indicators being computed', false)}
	{:else if !workspace.metrics.length && workspace.pendingPhases.includes('indicator_computation')}
		<!-- A run that will compute them, still preparing the data they read. -->
		<div class="space-y-1">
			<div class="flex items-center gap-2 text-sm">
				<Spinner class={`size-3.5 ${conditionTextClass('busy')}`} aria-hidden="true" />
				<span class="font-medium">{msg.analysis_preparing_data()}</span>
			</div>
			<p class="text-muted-foreground text-2xs">{msg.analysis_preparing_data_hint()}</p>
		</div>
	{:else if !workspace.metrics.length && workspace.upcomingTopics.length}
		<!-- Nothing published and nothing computing (never run, setup incomplete):
			 the catalog, greyed, so the reader sees what a run would give them. -->
		<p class="text-muted-foreground text-2xs">{msg.analysis_preview_hint()}</p>
		{@render topicRows(msg.analysis_preview_label(), true)}
	{:else}
		{#if workspace.indicatorProgress}<p class="text-muted-foreground text-xs">
				{msg.analysis_previous_results()}
			</p>{/if}
		<IndicatorList {workspace} {marks} {muted} />
	{/if}
</div>
