<script lang="ts">
	import { projectMetricsQuery, savedDisplay, type ProjectMetric } from '#lib/api/metrics.js';
	import { metricGroups, placeOf } from '#lib/components/indicators/families.js';
	import { BAND } from '#lib/components/indicators/listStyles.js';
	import Setting from '#lib/components/settings/Setting.svelte';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { QueryState } from '#lib/components/ui/query-state/index.js';
	import { SearchField } from '#lib/components/ui/search-field/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { settingLink } from '#lib/settings/registry.js';
	import { matchesWords } from '#lib/search.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	// Which published metrics Analysis lists, by topic and group. Only a choice that differs from the
	// code's default is stored, so a later change of default reaches the project.
	const query = projectMetricsQuery(() => ({
		projectId: projectStore.id,
		savedDisplay: savedDisplay(projectStore.lastSavedJson)
	}));
	const metrics = $derived(query.data?.items ?? []);
	const noTimetables = $derived(!projectStore.config.sources.gtfs?.length);

	const uid = $props.id();
	let search = $state('');
	const asked = $derived(search.trim());
	const topics = $derived(
		metricGroups(
			metrics
				.filter((one) =>
					matchesWords(asked, [one.short_label, one.label, one.group_label, one.topic_label])
				)
				.map((metric) => ({ ...placeOf(metric), metric }))
		)
	);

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
		{#each topics as { topic, label, groups } (topic)}
			{const own = $derived(groups.flatMap(({ items }) => items.map(({ metric }) => metric)))}
			{const on = $derived(own.filter(isShown).length)}
			<fieldset class="space-y-1 pt-3">
				<legend class="sr-only">{label}</legend>
				<div class="flex items-center justify-between gap-3 border-b pb-1 font-medium">
					{#if asked}
						<span class="text-sm">{label}</span>
					{:else}
						<Checkbox
							{label}
							checked={on === own.length}
							indeterminate={on > 0 && on < own.length}
							onCheckedChange={() => show(own, on < own.length)}
						/>
						<span class="text-muted-foreground text-xs font-normal tabular-nums">
							{m.indicators_shown_count({ n: on, total: own.length })}
						</span>
					{/if}
				</div>
				{#each groups as { group, label: heading, items } (group)}
					{#if heading}
						<div id={`${uid}-${group}`} class={[BAND, 'rounded-sm px-4']}>{heading}</div>
					{/if}
					<ul class="sm:columns-2" aria-labelledby={heading ? `${uid}-${group}` : undefined}>
						{#each items as { metric } (metric.key)}
							<li class="break-inside-avoid pl-4">
								<Checkbox
									label={metric.short_label}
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
				{/each}
			</fieldset>
		{:else}
			<p class="text-muted-foreground text-sm">{m.indicators_not_found()}</p>
		{/each}
	</QueryState>
</Setting>
