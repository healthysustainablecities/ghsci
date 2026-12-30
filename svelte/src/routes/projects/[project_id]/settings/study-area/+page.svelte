<script lang="ts">
	import GridSetting from '#lib/components/aggregation/GridSetting.svelte';
	import OwnAreasSetting from '#lib/components/aggregation/OwnAreasSetting.svelte';
	import BoundarySetting from '#lib/components/region/BoundarySetting.svelte';
	import Setting from '#lib/components/settings/Setting.svelte';
	import SettingsGroup from '#lib/components/settings/SettingsGroup.svelte';
	import SettingsPage from '#lib/components/settings/SettingsPage.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
</script>

<SettingsPage page="study-area">
	<SettingsGroup>
		<BoundarySetting />
		<Setting id="buffer" />
	</SettingsGroup>
	<SettingsGroup
		title={m.settings_group_results()}
		more={projectStore.config.metric_crs ? ['projection', 'projection-error'] : ['projection']}
	>
		<OwnAreasSetting />
		<GridSetting />
	</SettingsGroup>
</SettingsPage>
