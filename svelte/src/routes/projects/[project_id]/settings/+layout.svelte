<script lang="ts">
	import { page } from '$app/state';
	import SectionShell from '#lib/components/settings/SectionShell.svelte';
	import SettingsGuidanceMessage from '#lib/components/settings/SettingsGuidanceMessage.svelte';
	import SettingsNextStep from '#lib/components/settings/SettingsNextStep.svelte';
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

	<SettingsGuidanceMessage section={activeReadinessSection} />
	{@render children()}
</SectionShell>
