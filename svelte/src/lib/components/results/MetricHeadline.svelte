<script lang="ts">
	// The city's figure for the painted metric in one sentence, where its squares have
	// no distribution to chart. The sentence is the Overview's own (`topicViews`): a
	// metric it has none for shows nothing here.
	import { citySummaryQuery } from '#lib/api/citySummary.js';
	import { projectMetricsQuery, savedDisplay } from '#lib/api/metrics.js';
	import { topicViews, type TopicInput } from '#lib/components/project/home/topics.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	let {
		projectId,
		metricKey,
		version,
		config,
		outdated
	}: {
		projectId: string;
		metricKey: string;
		/** The published whole-city results, as `citySummaryQuery` keys them. */
		version: string;
		config: TopicInput['config'];
		outdated: boolean;
	} = $props();

	const summary = citySummaryQuery(
		() => projectId,
		() => version
	);
	const catalog = projectMetricsQuery(() => ({
		projectId,
		savedDisplay: savedDisplay(projectStore.lastSavedJson)
	}));
	const measure = $derived.by(() => {
		const [figures, metrics] = [summary.data, catalog.data];
		if (!figures || !metrics) return null;
		return topicViews({
			metrics: metrics.items,
			figures: figures.figures,
			heatWindow: figures.heat_window ?? null,
			config,
			outdated
		})
			.flatMap((topic) => topic.measures)
			.find((one) => one.metric === metricKey && one.text !== null);
	});
</script>

{#if measure}
	<p
		data-slot="metric-headline"
		class="bg-card text-card-foreground max-w-[26rem] rounded-3xl border px-4 py-2 text-center text-sm shadow-md max-sm:mr-11 max-sm:self-stretch"
	>
		<span class="font-semibold tabular-nums">{measure.text}</span>
		{measure.statement}
	</p>
{/if}
