<script lang="ts">
	import { page } from '$app/state';
	import { toast } from 'svelte-sonner';
	import SectionShell from '#lib/components/settings/SectionShell.svelte';
	import SettingsGuidanceMessage from '#lib/components/settings/SettingsGuidanceMessage.svelte';
	import SettingsNextStep from '#lib/components/settings/SettingsNextStep.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { StatusPill } from '#lib/components/ui/status-pill/index.js';
	import { projectPath, settingsHref } from '#lib/nav/paths.js';
	import { getProjectReadiness } from '#lib/settings/readiness.js';
	import { settingsSections } from '#lib/settings/sections.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import * as m from '#lib/paraglide/messages.js';
	import type { Snippet } from 'svelte';

	let { children }: { children: Snippet } = $props();

	// Draft autosave status — settings is the only place that edits the config
	// draft, so the sync pill lives here (not the global top bar, where it would
	// read "Changes saved" about nothing on every other route).
	const syncVariant = $derived(
		projectStore.syncStatus === 'synced'
			? 'saved'
			: projectStore.syncStatus === 'saving'
				? 'working'
				: 'error'
	);
	const syncLabel = $derived(
		projectStore.syncStatus === 'synced'
			? m.settings_sync_saved()
			: projectStore.syncStatus === 'saving'
				? m.settings_sync_saving()
				: m.settings_sync_error()
	);

	const failure = $derived(projectStore.failure);
	async function loadLatest() {
		if (!(await projectStore.reload())) toast.error(m.settings_outdated_load_failed());
	}

	const readiness = $derived(getProjectReadiness(projectStore.config));
	const activeReadinessSection = $derived.by(() =>
		readiness.sections.find(
			(section) => page.url.pathname === projectPath(projectStore.id, section.href)
		)
	);
	const statusBySlug = $derived(
		Object.fromEntries(readiness.sections.map(({ slug, status }) => [slug, status]))
	);

	// A word per row, not a glyph: `*` reads as "this field is required", which is the
	// opposite of "you have not filled this in". `optional` earns a word too, or an
	// unset-but-fine section would look the same as a done one.
	const STATUS_LABEL: Record<string, () => string> = {
		missing: m.settings_status_required,
		warning: m.settings_status_check,
		optional: m.settings_status_optional
	};
	const sections = $derived(
		settingsSections.map(({ slug, label }) => {
			const status = statusBySlug[slug] ?? '';
			const word = STATUS_LABEL[status]?.();
			return {
				href: settingsHref(projectStore.id, slug),
				label,
				status: word ? { label: word, quiet: status === 'optional' } : undefined
			};
		})
	);
</script>

<SectionShell
	title={m.settings_breadcrumb_settings()}
	back={{ href: projectPath(projectStore.id), label: m.settings_breadcrumb_overview() }}
	{sections}
	listLabel={m.settings_sections_label()}
>
	{#snippet listHead()}
		{#if !readiness.complete}
			<!-- Only while there is something left to do: finished, the pinned bar already
				 says "Setup complete". -->
			<section class="max-lg:px-3 max-lg:pt-2">
				<p class="text-muted-foreground text-xs">
					{m.settings_setup_progress({
						done: String(readiness.completedRequiredCount),
						total: String(readiness.requiredCount)
					})}
				</p>
				<div class="bg-muted mt-2 h-1.5 overflow-hidden rounded-full">
					<div
						class="bg-primary h-full rounded-full transition-all"
						style={`width: ${(readiness.completedRequiredCount / readiness.requiredCount) * 100}%`}
					></div>
				</div>
			</section>
		{/if}
	{/snippet}
	{#snippet status()}
		<StatusPill variant={syncVariant} label={syncLabel} />
	{/snippet}
	{#snippet footer()}
		<!-- Last in DOM order, so reading order still puts "what now" after the work. -->
		<SettingsNextStep
			projectId={projectStore.id}
			{readiness}
			currentSlug={activeReadinessSection?.slug ?? ''}
		/>
	{/snippet}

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
	<SettingsGuidanceMessage section={activeReadinessSection} />
	<!-- Editors take the settings once, when they are drawn. -->
	{#key projectStore.loads}
		{@render children()}
	{/key}
</SectionShell>
