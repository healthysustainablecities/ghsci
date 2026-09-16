<script lang="ts">
	import { page } from '$app/state';
	import SettingsBreadcrumb from '$lib/components/settings/SettingsBreadcrumb.svelte';
	import SettingsGuidanceMessage from '$lib/components/settings/SettingsGuidanceMessage.svelte';
	import SettingsNextStep from '$lib/components/settings/SettingsNextStep.svelte';
	import { StatusPill } from '$lib/components/ui/status-pill';
	import { projectPath, settingsHref } from '$lib/nav/paths';
	import { getProjectReadiness } from '$lib/settings/readiness';
	import { settingsSections } from '$lib/settings/sections';
	import { projectStore } from '$lib/stores/project.svelte';
	import { cn } from '$lib/utils';
	import * as m from '$lib/paraglide/messages';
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

	// Settings actions are inline in each section body — no top-bar action here.

	const readiness = $derived(getProjectReadiness(projectStore.config));
	const activeReadinessSection = $derived.by(() =>
		readiness.sections.find(
			(section) => page.url.pathname === projectPath(projectStore.id, section.href)
		)
	);
	const markerBySlug = $derived.by(() =>
		Object.fromEntries(readiness.sections.map((section) => [section.slug, section]))
	);
</script>

<!-- `min-h-full` + `flex-col`: `<main>` is the app's only scroll pane, so the two
	 sticky strips below resolve against it. The middle section takes `flex-1` so a
	 short section still pushes the forward bar to the bottom of the pane rather
	 than leaving it floating under one card. -->
<div class="flex min-h-full flex-col">
	<div
		class="bg-background/95 supports-[backdrop-filter]:bg-background/80 sticky top-0 z-20 border-b backdrop-blur"
	>
		<div class="mx-auto w-full max-w-6xl px-6">
			<SettingsBreadcrumb
				projectId={projectStore.id}
				sectionLabel={activeReadinessSection?.label ?? ''}
			/>
		</div>
	</div>

	<div
		class="mx-auto flex w-full max-w-6xl flex-1 flex-col gap-6 px-6 pt-8 pb-10 lg:flex-row lg:gap-8"
	>
		<!-- Sticky, and only from `lg`: below that the sidebar stacks ABOVE the form,
			 where pinning it would eat the top of every screen. Its own scrollbar
			 because eleven sections plus the meter can outgrow a short viewport. -->
		<nav
			class="w-full shrink-0 lg:sticky lg:top-11 lg:max-h-[calc(100dvh-8rem)] lg:w-52 lg:overflow-y-auto"
			aria-label={m.settings_sections_label()}
		>
			<div class="space-y-5">
				{#if !readiness.complete}
					<!-- Only while there is something left to do. Finished, the pinned bar
						 already says "Setup complete", and a full green meter is a
						 permanent congratulation taking 60px off the top of the rail.
						 The label names its own referent: the list below has twelve
						 entries and "4/4" never said which four it counted. -->
					<section>
						<p class="text-muted-foreground text-xs">
							{m.settings_setup_progress({
								done: String(readiness.completedRequiredCount),
								total: String(readiness.requiredCount)
							})}
						</p>
						<div class="bg-muted mt-2 h-1.5 overflow-hidden rounded-full">
							<div
								class="bg-attention h-full rounded-full transition-all"
								style={`width: ${(readiness.completedRequiredCount / readiness.requiredCount) * 100}%`}
							></div>
						</div>
					</section>
				{/if}

				<!-- No "Settings" heading: the breadcrumb above says it, and this list is
					 already a `nav` labelled "Settings sections". -->
				<ul class="space-y-1">
					{#each settingsSections as s (s.slug)}
						{@const href = settingsHref(projectStore.id, s.slug)}
						{@const active = page.url.pathname === href || page.url.pathname.startsWith(href + '/')}
						{@const readinessSection = markerBySlug[s.slug]}
						<li>
							<a
								{href}
								aria-current={active ? 'page' : undefined}
								aria-label={readinessSection?.marker ? `${s.label}, needs attention` : s.label}
								class={cn(
									'flex items-center justify-between gap-2 rounded-md px-3 py-2 text-sm transition-colors',
									active
										? 'bg-primary text-primary-foreground font-medium'
										: 'text-muted-foreground hover:bg-accent hover:text-accent-foreground'
								)}
							>
								<span>{s.label}</span>
								{#if readinessSection?.marker}
									<span
										aria-hidden="true"
										class={cn(
											'text-xs font-bold',
											active ? 'text-primary-foreground' : 'text-amber-500'
										)}>{readinessSection.marker}</span
									>
								{/if}
							</a>
						</li>
					{/each}
				</ul>

				<StatusPill variant={syncVariant} label={syncLabel} />
			</div>
		</nav>

		<div class="min-w-0 flex-1 space-y-4">
			<SettingsGuidanceMessage section={activeReadinessSection} />
			{@render children()}
		</div>
	</div>

	<!-- Last in DOM order, so reading order still puts "what now" after the work —
		 it is only PAINTED pinned. A sticky element occupies its slot at the end of
		 the flow, so scrolled to the bottom it covers nothing. -->
	<SettingsNextStep
		projectId={projectStore.id}
		{readiness}
		currentSlug={activeReadinessSection?.slug ?? ''}
	/>
</div>
