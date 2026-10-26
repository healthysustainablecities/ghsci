<script lang="ts">
	// Preferences is built like a project's Settings: a page per section, a sidebar
	// between them, and a path strip whose first crumb is the way out — to the open
	// project's Overview, as in Settings, or to the projects when none is open. What Settings has on
	// top (the setup meter, per-section status, the next-step bar, the save pill)
	// has nothing to say here: preferences apply at once, in no particular order.
	import { page } from '$app/state';
	import { ChevronRight } from '@lucide/svelte';
	import { PREFERENCE_GROUPS } from '#lib/components/preferences/registry.js';
	import { projectPath } from '#lib/nav/paths.js';
	import * as m from '#lib/paraglide/messages.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let { children }: { children: Snippet } = $props();

	const hrefOf = (id: string) => `/preferences/${id}`;
	const current = $derived(
		PREFERENCE_GROUPS.find((group) => page.url.pathname === hrefOf(group.id))
	);
</script>

<div class="flex min-h-full flex-col">
	<div
		class="bg-background/95 supports-[backdrop-filter]:bg-background/80 sticky top-0 z-20 border-b backdrop-blur"
	>
		<div class="mx-auto w-full max-w-6xl px-6">
			<nav
				aria-label={m.settings_breadcrumb_label()}
				class="flex h-11 items-center gap-1.5 text-sm"
			>
				<a
					href={projectStore.id ? projectPath(projectStore.id) : '/?projects'}
					class="text-muted-foreground hover:text-foreground transition-colors"
				>
					{projectStore.id ? m.settings_breadcrumb_overview() : m.preferences_breadcrumb_projects()}
				</a>
				<ChevronRight class="text-muted-foreground/60 size-3.5 shrink-0" aria-hidden="true" />
				<span class="text-muted-foreground">{m.preferences_title()}</span>
				{#if current}
					<ChevronRight class="text-muted-foreground/60 size-3.5 shrink-0" aria-hidden="true" />
					<span class="text-foreground font-medium" aria-current="page">{current.label}</span>
				{/if}
			</nav>
		</div>
	</div>

	<div
		class="mx-auto flex w-full max-w-6xl flex-1 flex-col gap-6 px-6 pt-8 pb-10 lg:flex-row lg:gap-8"
	>
		<nav
			class="w-full shrink-0 lg:sticky lg:top-11 lg:max-h-[calc(100dvh-8rem)] lg:w-52 lg:overflow-y-auto"
			aria-label={m.preferences_sections()}
		>
			<ul class="space-y-1">
				{#each PREFERENCE_GROUPS.filter((group) => !group.hidden) as group (group.id)}
					{@const active = group === current}
					<li>
						<a
							href={hrefOf(group.id)}
							aria-current={active ? 'page' : undefined}
							class={cn(
								'flex items-center rounded-md px-3 py-2 text-sm transition-colors',
								active
									? 'bg-primary text-primary-foreground font-medium'
									: 'text-muted-foreground hover:bg-accent hover:text-accent-foreground'
							)}
						>
							<span class="truncate">{group.label}</span>
						</a>
					</li>
				{/each}
			</ul>
		</nav>

		<div class="min-w-0 flex-1 space-y-4">
			{@render children()}
		</div>
	</div>
</div>
