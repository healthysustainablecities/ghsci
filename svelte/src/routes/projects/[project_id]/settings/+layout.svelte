<script lang="ts">
	import { page } from '$app/state';
	import { projectPath, settingsHref } from '$lib/nav/paths';
	import SettingsGuidanceMessage from '$lib/components/settings/SettingsGuidanceMessage.svelte';
	import { getProjectReadiness } from '$lib/settings/readiness';
	import { settingsSections } from '$lib/settings/sections';
	import { projectStore } from '$lib/stores/project.svelte';
	import { cn } from '$lib/utils';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { StatusPill } from '$lib/components/ui/status-pill';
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
			? 'Changes saved'
			: projectStore.syncStatus === 'saving'
				? 'Autosaving…'
				: 'Sync error'
	);

	// Settings edit the current project's draft — there must be one. With no
	// project open (e.g. a deep-link before selecting), bounce to the root
	// route, which renders the ProjectSelector. Wait for the reload-resume to
	// settle first (`resuming`) — otherwise a hard reload bounces home while the
	// store is still restoring the project's id from localStorage.
	$effect(() => {
		// The project layout above owns opening/guarding the project now.
	});

	// Settings actions are inline in each section body — no top-bar action here.
	$effect(() => {
		topbar.clear();
	});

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

<div class="mx-auto flex max-w-6xl flex-col gap-6 px-6 py-10 lg:flex-row lg:gap-8">
	<nav class="w-full shrink-0 lg:w-52" aria-label="Settings sections">
		<div class="space-y-5">
			<section>
				<div class="flex items-center justify-between gap-3">
					<h3 class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">
						Project setup
					</h3>
					<span class="text-muted-foreground text-xs tabular-nums">
						{readiness.completedRequiredCount}/{readiness.requiredCount}
					</span>
				</div>
				<p class="text-muted-foreground mt-1 text-xs">
					{readiness.completedRequiredCount} of {readiness.requiredCount} required complete
				</p>
				<div class="bg-muted mt-2 h-1.5 overflow-hidden rounded-full">
					<div
						class={cn(
							'h-full rounded-full transition-all',
							readiness.complete ? 'bg-emerald-500' : 'bg-amber-500'
						)}
						style={`width: ${(readiness.completedRequiredCount / readiness.requiredCount) * 100}%`}
					></div>
				</div>
			</section>

			<h3 class="text-muted-foreground mb-3 text-xs font-semibold tracking-wide uppercase">
				Settings Sections
			</h3>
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
									: 'text-muted-foreground hover:bg-muted hover:text-foreground'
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
