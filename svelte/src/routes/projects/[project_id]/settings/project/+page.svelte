<script lang="ts">
	import CountrySetting from '#lib/components/country/CountrySetting.svelte';
	import Setting from '#lib/components/settings/Setting.svelte';
	import SettingsGroup from '#lib/components/settings/SettingsGroup.svelte';
	import SettingsPage from '#lib/components/settings/SettingsPage.svelte';
	import { ActionRow } from '#lib/components/ui/action-row/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { projectPath } from '#lib/nav/paths.js';
	import * as m from '#lib/paraglide/messages.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
</script>

<SettingsPage page="project">
	<SettingsGroup settings={['name', 'description']}>
		<CountrySetting />
		<Setting id="target-year" />
	</SettingsGroup>
	<SettingsGroup>
		<ActionRow title={m.project_file_title()} description={m.project_file_hint()}>
			<Button
				variant="outline"
				size="sm"
				href={projectPath(projectStore.id, 'settings/project/file')}
			>
				{m.project_file_open()}
			</Button>
		</ActionRow>
	</SettingsGroup>
</SettingsPage>
