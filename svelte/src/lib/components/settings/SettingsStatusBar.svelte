<script lang="ts">
	import * as m from '#lib/paraglide/messages.js';
	import { problems } from '#lib/settings/draft.svelte.js';
	import { needs } from '#lib/settings/readiness.js';
	import { settingLink, settingOf, type SettingId } from '#lib/settings/registry.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	// What is next, in one line under every Settings page: a value to correct, or one still
	// to give. The run is the top bar's to say.
	const unsaved = $derived([...problems.keys()].find((id) => id !== 'file'));
	const missing = $derived(needs(projectStore.config)[0]);
	const link = $derived(unsaved ?? missing);
</script>

{#snippet toSetting(id: SettingId, text: string)}
	<a href={settingLink(projectStore.id, id)} class="text-foreground font-medium underline">
		{text}
	</a>
{/snippet}

<!-- Always there, so that what appears in it is announced. -->
<div
	role="status"
	class={link &&
		'bg-background/95 supports-[backdrop-filter]:bg-background/80 sticky bottom-0 z-20 border-t backdrop-blur'}
>
	{#if link}
		<div class="mx-auto flex min-h-11 max-w-6xl items-center px-4 text-sm sm:px-6">
			{#if unsaved}
				{@render toSetting(unsaved, m.settings_not_saved({ setting: settingOf(unsaved).label() }))}
			{:else if missing}
				{@render toSetting(missing, m.settings_needed({ setting: settingOf(missing).label() }))}
			{/if}
		</div>
	{/if}
</div>
