<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { Segmented } from '#lib/components/ui/segmented/index.js';
	import { Monitor, Moon, Sun } from '@lucide/svelte';
	import { themeStore, type ThemeMode } from '#lib/stores/theme.svelte.js';
	import * as m from '#lib/paraglide/messages.js';
	import PreferenceSection from './PreferenceSection.svelte';
	import PreferenceRow from './PreferenceRow.svelte';

	const OPTIONS = [
		{ value: 'light', label: m.theme_light(), icon: Sun },
		{ value: 'dark', label: m.theme_dark(), icon: Moon },
		{ value: 'system', label: m.theme_system(), icon: Monitor }
	] as const;
</script>

<ConfigSection title={m.appearance_title()} description={m.appearance_description()}>
	<PreferenceSection class="max-w-2xl">
		<PreferenceRow label={m.theme_title()} description={m.theme_description()}>
			<div class="flex items-center">
				<Segmented
					value={themeStore.mode}
					onValueChange={(v) => themeStore.setMode(v as ThemeMode)}
					options={OPTIONS}
					label={m.theme_title()}
				/>
			</div>
		</PreferenceRow>
	</PreferenceSection>
</ConfigSection>
