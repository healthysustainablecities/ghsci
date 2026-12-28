<script lang="ts">
	import { beforeNavigate, goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import SectionShell from '#lib/components/settings/SectionShell.svelte';
	import SettingsStatusBar from '#lib/components/settings/SettingsStatusBar.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { StatusPill } from '#lib/components/ui/status-pill/index.js';
	import { projectPath, settingsHref } from '#lib/nav/paths.js';
	import { problems } from '#lib/settings/draft.svelte.js';
	import { needs } from '#lib/settings/readiness.js';
	import { PAGES, settingOf, type PageSlug } from '#lib/settings/registry.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import * as m from '#lib/paraglide/messages.js';
	import type { Snippet } from 'svelte';

	let { children }: { children: Snippet } = $props();

	// Draft autosave status — settings is the only place that edits the config
	// draft, so the sync pill lives here (not the global top bar, where it would
	// read "Changes saved" about nothing on every other route).
	const sync = $derived.by(() => {
		switch (projectStore.syncStatus) {
			case 'synced':
				return { variant: 'saved', label: m.settings_sync_saved() } as const;
			case 'saving':
				return { variant: 'working', label: m.settings_sync_saving() } as const;
			default:
				return { variant: 'error', label: m.settings_sync_error() } as const;
		}
	});

	const failure = $derived(projectStore.failure);
	async function loadLatest() {
		if (!(await projectStore.reload())) toast.error(m.settings_outdated_load_failed());
	}

	const missing = $derived(new Set(needs(projectStore.config).map((id) => settingOf(id).page)));
	const sections = $derived(
		(Object.keys(PAGES) as PageSlug[]).map((page) => ({
			href: settingsHref(projectStore.id, page),
			label: PAGES[page](),
			status: missing.has(page) ? { label: m.settings_status_required() } : undefined
		}))
	);

	// A value that was not saved is lost with its page: ask first.
	let leaving = $state<URL | null>(null);
	beforeNavigate((navigation) => {
		if (!problems.size || navigation.to?.url.pathname === navigation.from?.url.pathname) return;
		navigation.cancel();
		if (navigation.to && !navigation.willUnload) leaving = navigation.to.url;
	});
	function leave(): void {
		problems.clear();
		if (leaving) void goto(leaving);
	}
</script>

<SectionShell
	title={m.settings_breadcrumb_settings()}
	back={{ href: projectPath(projectStore.id), label: m.settings_breadcrumb_overview() }}
	{sections}
	listLabel={m.settings_sections_label()}
>
	{#snippet status()}
		<StatusPill {...sync} />
	{/snippet}
	{#snippet footer()}<SettingsStatusBar />{/snippet}

	{#if failure?.outdated}
		<InlineMessage
			class="mb-6"
			variant="warning"
			title={m.settings_outdated_title()}
			description={m.settings_outdated_description()}
		>
			<div class="flex flex-wrap gap-2">
				<Button size="sm" onclick={loadLatest}>{m.settings_outdated_load()}</Button>
				<Button size="sm" variant="outline" onclick={() => void projectStore.keepMine()}>
					{m.settings_outdated_keep()}
				</Button>
			</div>
		</InlineMessage>
	{:else if failure?.reason}
		<InlineMessage
			class="mb-6"
			variant="error"
			title={m.settings_unsaved_title()}
			description={failure.reason}
			actionLabel={m.project_unsaved_discard()}
			onAction={loadLatest}
		/>
	{:else if failure}
		<InlineMessage
			class="mb-6"
			variant="warning"
			title={m.settings_unsaved_title()}
			description={m.settings_unsaved_retrying()}
		/>
	{/if}
	<!-- Editors take the settings once, when they are drawn. -->
	{#key projectStore.loads}
		{@render children()}
	{/key}
</SectionShell>

<ConfirmDialog
	bind:open={() => leaving !== null, (open) => !open && (leaving = null)}
	title={m.settings_leave_title()}
	description={m.settings_leave_description()}
	confirmLabel={m.settings_leave_confirm()}
	onconfirm={leave}
/>
