<script lang="ts">
	import { Button } from '#lib/components/ui/button/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { problems } from '#lib/settings/draft.svelte.js';
	import { needs } from '#lib/settings/readiness.js';
	import { settingLink, settingOf, type SettingId } from '#lib/settings/registry.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { currentRun } from '#lib/workflow/currentRun.svelte.js';
	import { cn } from '#lib/utils.js';

	// What is next, in one line under every Settings page: a value to correct, one still to
	// give, or what the results need.
	const unsaved = $derived(problems.keys().next().value as SettingId | undefined);
	const missing = $derived(needs(projectStore.config)[0]);
	const run = $derived(currentRun.current);
	const status = $derived(run?.status);
	const ask = $derived(status?.ask);
	const link = $derived(unsaved ?? missing);
</script>

{#snippet toSetting(id: SettingId, text: string)}
	<a href={settingLink(projectStore.id, id)} class="text-foreground font-medium underline">
		{text}
	</a>
{/snippet}

<div
	role="status"
	class={cn(
		'bg-background/95 supports-[backdrop-filter]:bg-background/80 bottom-0 z-20 border-t backdrop-blur',
		// On a phone it would cover a row for no more than good news.
		link ? 'sticky' : 'sm:sticky'
	)}
>
	<div
		class="text-muted-foreground mx-auto flex min-h-11 max-w-6xl flex-wrap items-center justify-between gap-x-4 gap-y-1 px-4 text-sm sm:px-6"
	>
		{#if unsaved}
			{@render toSetting(unsaved, m.settings_not_saved({ setting: settingOf(unsaved).label() }))}
		{:else if missing}
			{@render toSetting(missing, m.settings_needed({ setting: settingOf(missing).label() }))}
		{:else if status}
			<span>{status.headline}</span>
		{/if}
		{#if run && !missing && ask && ask.kind !== 'link' && ask.kind !== 'cancel'}
			<Button size="sm" disabled={ask.disabled} onclick={() => run.act(ask.kind)}>
				{ask.label}
			</Button>
		{/if}
	</div>
</div>
