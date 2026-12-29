<script lang="ts">
	import { projectMetricsQuery, savedDisplay, type ProjectMetric } from '#lib/api/metrics.js';
	import Setting from '#lib/components/settings/Setting.svelte';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { QueryState } from '#lib/components/ui/query-state/index.js';
	import { SearchField } from '#lib/components/ui/search-field/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { settingLink } from '#lib/settings/registry.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	// Which published metrics Analysis lists, by topic. Only a choice that differs from the
	// code's default is stored, so a later change of default reaches the project.
	const query = projectMetricsQuery(() => ({
		projectId: projectStore.id,
		savedDisplay: savedDisplay(projectStore.lastSavedJson)
	}));
	const metrics = $derived(query.data?.items ?? []);
	const noTimetables = $derived(!projectStore.config.sources.gtfs?.length);

	let search = $state('');
	const asked = $derived(search.trim().toLocaleLowerCase());
	const groups = $derived([
		...Map.groupBy(
			metrics.filter(({ label }) => label.toLocaleLowerCase().includes(asked)),
			({ topic }) => topic
		)
	]);

	const isShown = (metric: ProjectMetric): boolean =>
		(projectStore.config.indicators?.display?.[metric.key] ?? metric.default_display) === 'shown';

	function show(chosen: readonly ProjectMetric[], on: boolean): void {
		const { config } = projectStore;
		config.indicators ??= { overrides: {}, display: {} };
		config.indicators.display ??= {};
		const { display } = config.indicators;
		const state = on ? 'shown' : 'hidden';
		for (const { key, default_display } of chosen)
			if (state === default_display) delete display[key];
			else display[key] = state;
	}
</script>

<Setting id="shown">
	<QueryState
		loading={!query.data}
		loadingMessage={m.indicators_loading()}
		failed={!query.data && query.isError && m.indicators_load_failed()}
		onretry={() => void query.refetch()}
	>
		<SearchField bind:value={search} label={m.indicator_list_search()} />
		{#each groups as [topic, own] (topic)}
			{@const on = own.filter(isShown).length}
			<fieldset class="space-y-1 pt-3">
				<legend class="sr-only">{own[0].topic_label}</legend>
				<div class="flex items-center justify-between gap-3 border-b pb-1 font-medium">
					{#if asked}
						<span class="text-sm">{own[0].topic_label}</span>
					{:else}
						<Checkbox
							label={own[0].topic_label}
							checked={on === own.length}
							indeterminate={on > 0 && on < own.length}
							onCheckedChange={() => show(own, on < own.length)}
						/>
						<span class="text-muted-foreground text-xs font-normal tabular-nums">
							{m.indicators_shown_count({ n: on, total: own.length })}
						</span>
					{/if}
				</div>
				<ul class="sm:columns-2">
					{#each own as metric (metric.key)}
						<li class="break-inside-avoid pl-4">
							<Checkbox
								label={metric.label}
								checked={isShown(metric)}
								onCheckedChange={(checked) => show([metric], checked)}
							/>
							{#if metric.needs_timetables && noTimetables}
								<a
									href={settingLink(projectStore.id, 'timetables')}
									class="text-muted-foreground touch-area ml-8.5 text-xs underline"
								>
									{m.indicators_need_timetables()}
								</a>
							{/if}
						</li>
					{/each}
				</ul>
			</fieldset>
		{:else}
			<p class="text-muted-foreground text-sm">{m.indicators_not_found()}</p>
		{/each}
	</QueryState>
</Setting>
