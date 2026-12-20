<script lang="ts">
	// Which published metrics this project shows in Analysis and which it computes:
	// one row per metric, grouped by topic, with a Show and a Compute switch. Writes
	// config.indicators.display in the autosaving draft, and only a choice that
	// differs from the code default (back to the default = the key is removed, so a
	// later change of default reaches the project). The server's list says what each
	// metric resolves to, including the ones a switched-off metric takes with it.
	import { projectStore, type IndicatorsCfg } from '#lib/stores/project.svelte.js';
	import { projectMetricsQuery, savedDisplay, type ProjectMetric } from '#lib/api/metrics.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import * as m from '#lib/paraglide/messages.js';

	type State = ProjectMetric['display'];

	const query = projectMetricsQuery(() => ({
		projectId: projectStore.id,
		savedDisplay: savedDisplay(projectStore.lastSavedJson)
	}));
	const metrics = $derived(query.data?.items ?? []);
	const labelOf = $derived(new Map(metrics.map((metric) => [metric.key, metric.label])));
	const groups = $derived.by(() => {
		// Local to this derivation, never mutated after it: not reactive state.
		// eslint-disable-next-line svelte/prefer-svelte-reactivity
		const byTopic = new Map<string, { label: string; metrics: ProjectMetric[] }>();
		for (const metric of metrics) {
			const group = byTopic.get(metric.topic) ?? { label: metric.topic_label, metrics: [] };
			group.metrics.push(metric);
			byTopic.set(metric.topic, group);
		}
		return [...byTopic.entries()];
	});

	function cfg(): IndicatorsCfg {
		// Seed the section for drafts created before it existed.
		if (!projectStore.config.indicators)
			projectStore.config.indicators = { overrides: {}, display: {} };
		projectStore.config.indicators.display ??= {};
		return projectStore.config.indicators;
	}

	/** The row's state: this page's unsaved choice first, then what the server
	 *  resolved (which knows the cascade). */
	function stateOf(metric: ProjectMetric): State {
		const own = projectStore.config.indicators?.display?.[metric.key];
		if (own === 'off' || metric.off_reason.length) return 'off';
		return own ?? (metric.display === 'off' ? metric.default_display : metric.display);
	}

	function choose(metric: ProjectMetric, state: State) {
		const display = cfg().display;
		if (state === metric.default_display) delete display[metric.key];
		else display[metric.key] = state;
	}

	const names = (keys: string[]) => keys.map((key) => labelOf.get(key) ?? key).join(', ');
</script>

{#if metrics.length}
	<section class="mb-6 flex flex-col gap-4" aria-labelledby="metric-display-heading">
		<div>
			<h3 id="metric-display-heading" class="text-sm font-medium">{m.metric_display_title()}</h3>
			<p class="text-muted-foreground text-xs">{m.metric_display_help()}</p>
		</div>
		{#each groups as [topic, group] (topic)}
			<div class="rounded-md border">
				<div class="text-muted-foreground border-b px-4 py-2 text-xs font-medium">
					{group.label}
				</div>
				<ul class="divide-y">
					{#each group.metrics as metric (metric.key)}
						{@const state = stateOf(metric)}
						{@const locked = metric.off_reason.length > 0}
						<li class="flex flex-col gap-1 px-4 py-2">
							<div class="flex items-center gap-3">
								<span class="min-w-0 flex-1 truncate text-sm">{metric.label}</span>
								<span class="text-muted-foreground text-xs">{m.metric_display_show()}</span>
								<Switch
									checked={state === 'shown'}
									disabled={state === 'off'}
									onCheckedChange={(on) => choose(metric, on ? 'shown' : 'hidden')}
									aria-label={m.metric_display_show_label({ label: metric.label })}
								/>
								<span class="text-muted-foreground text-xs">{m.metric_display_compute()}</span>
								<Switch
									checked={state !== 'off'}
									disabled={locked}
									onCheckedChange={(on) => choose(metric, on ? metric.default_display : 'off')}
									aria-label={m.metric_display_compute_label({ label: metric.label })}
								/>
							</div>
							{#if locked}
								<p class="text-muted-foreground text-xs">
									{m.metric_display_off_because({ labels: names(metric.off_reason) })}
								</p>
							{:else if state === 'off' && metric.needed_by.length}
								<p class="text-warning text-xs">
									{metric.needed_by.length === 1
										? m.metric_display_needed_by_one({ labels: names(metric.needed_by) })
										: m.metric_display_needed_by_many({ labels: names(metric.needed_by) })}
								</p>
							{/if}
						</li>
					{/each}
				</ul>
			</div>
		{/each}
	</section>
{/if}
