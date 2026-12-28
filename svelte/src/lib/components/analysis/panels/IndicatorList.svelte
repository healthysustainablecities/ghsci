<script lang="ts">
	// The indicator picker on the shared grouped list: short names, a dot only on
	// a result that needs a look (out of date or failed), a check on the mapped one.
	// What a metric means is behind the legend's ⓘ, not here.
	import { Check } from '@lucide/svelte';
	import { StatusDot } from '#lib/components/ui/status-pill/index.js';
	import GroupedList from '#lib/components/ui/grouped-list/GroupedList.svelte';
	import { indicatorGroups, shortLabel } from '#lib/components/analysis/indicatorGroups.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import { settingLink } from '#lib/settings/registry.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		workspace,
		marks = new Map(),
		muted = false
	}: {
		workspace: AnalysisWorkspace;
		/** Current results get nothing, so a dot always means "look". */
		marks?: ReadonlyMap<string, 'stale' | 'failed'>;
		/** Nothing computed yet: the list says what a run will compute. */
		muted?: boolean;
	} = $props();
	const markLabel = (mark: 'stale' | 'failed') =>
		mark === 'failed' ? m.indicator_mark_failed() : m.indicator_mark_stale();
	const shown = $derived(workspace.metrics.filter((metric) => metric.display === 'shown'));
</script>

{#if workspace.metrics.length && !shown.length}
	<p class="text-muted-foreground p-3 text-sm">
		{m.indicators_none_shown()}
		<a href={settingLink(projectStore.id, 'shown')} class="text-foreground underline">
			{m.indicators_choose()}
		</a>
	</p>
{:else}
	<GroupedList
		label={m.indicator_list_label()}
		placeholder={m.indicator_list_search()}
		groups={indicatorGroups(shown)}
		itemKey={(metric) => metric.key}
		keywords={(metric) => [metric.label, metric.summary]}
		onSelect={(metric) => workspace.selectFamily(metric.key)}
		checked={(metric) => !muted && metric.key === workspace.selectedFamilyKey}
	>
		{#snippet row(metric)}
			{@const selected = metric.key === workspace.selectedFamilyKey && !muted}
			{@const mark = marks.get(metric.key)}
			<span
				class={[
					'min-w-0 flex-1 truncate',
					selected && 'font-medium',
					muted && 'text-muted-foreground'
				]}
				title={metric.summary}
			>
				{shortLabel(metric.label)}
			</span>
			{#if mark}
				<StatusDot
					condition={mark === 'failed' ? 'error' : 'attention'}
					label={markLabel(mark)}
					class="size-1.5"
				/>
			{/if}
			{#if selected}<Check class="size-4 shrink-0" aria-hidden="true" />{/if}
		{/snippet}
	</GroupedList>
{/if}
