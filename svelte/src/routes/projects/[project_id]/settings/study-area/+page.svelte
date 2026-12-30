<script lang="ts">
	import { projectionCheckQuery, type RegionInput } from '#lib/api/queries.js';
	import { problemOf } from '#lib/api/submit.js';
	import { debounced } from '#lib/async/debounced.svelte.js';
	import GridSetting from '#lib/components/aggregation/GridSetting.svelte';
	import OwnAreasSetting from '#lib/components/aggregation/OwnAreasSetting.svelte';
	import BoundarySetting from '#lib/components/region/BoundarySetting.svelte';
	import Setting from '#lib/components/settings/Setting.svelte';
	import SettingsGroup from '#lib/components/settings/SettingsGroup.svelte';
	import SettingsPage from '#lib/components/settings/SettingsPage.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { regionPreviewable } from '#lib/region/previewable.js';
	import { projectionRefusal } from '#lib/region/projectionRefusal.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	// The server's answer on the typed projection, before a run gives it.
	const typed = debounced(
		() => {
			const { metric_crs, region } = projectStore.config;
			return metric_crs?.id && regionPreviewable(region as RegionInput)
				? $state.snapshot({ region: region as RegionInput, projection: metric_crs })
				: null;
		},
		300,
		null
	);
	const check = projectionCheckQuery(() => typed.current);
	// Any other failure is the boundary's, or the server's: not said here.
	const refusal = $derived.by(() => {
		const problem = problemOf(check.error);
		return problem?.code === 'metric_crs_invalid' ? projectionRefusal(problem.context) : null;
	});
</script>

<SettingsPage page="study-area">
	<SettingsGroup>
		<BoundarySetting />
		<Setting id="buffer" />
	</SettingsGroup>
	<SettingsGroup
		title={m.settings_group_results()}
		more={projectStore.config.metric_crs ? ['projection', 'projection-error'] : ['projection']}
		openMore={refusal != null}
	>
		<OwnAreasSetting />
		<GridSetting />
		{#snippet moreChildren()}
			<Setting id="projection" error={refusal} />
			{#if projectStore.config.metric_crs}
				<Setting id="projection-error" />
			{/if}
		{/snippet}
	</SettingsGroup>
</SettingsPage>
