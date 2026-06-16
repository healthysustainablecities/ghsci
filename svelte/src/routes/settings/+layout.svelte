<script lang="ts">
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { settingsSections } from '$lib/settings/sections';
	import { projectStore } from '$lib/stores/project.svelte';
	import { cn } from '$lib/utils';
	import { topbar } from '$lib/stores/topbar.svelte';
	import type { Snippet } from 'svelte';

	let { children }: { children: Snippet } = $props();

	// Settings edit the current project's draft — there must be one. With no
	// project open (e.g. a deep-link before selecting), bounce to the root
	// route, which renders the ProjectSelector. Wait for the reload-resume to
	// settle first (`resuming`) — otherwise a hard reload bounces home while the
	// store is still restoring the project's id from localStorage.
	$effect(() => {
		if (!projectStore.resuming && !projectStore.id) goto('/');
	});

	// Settings actions are inline in each section body — no top-bar action here.
	$effect(() => {
		topbar.clear();
	});
</script>

<div class="mx-auto flex max-w-6xl gap-8 px-6 py-10">
	<nav class="w-52 shrink-0" aria-label="Settings sections">
		<div>
			<h3 class="text-muted-foreground mb-3 text-xs font-semibold tracking-wide uppercase">
				Settings Sections
			</h3>
			<ul class="space-y-1">
				{#each settingsSections as s (s.slug)}
					{@const href = `/settings/${s.slug}`}
					{@const active = page.url.pathname === href || page.url.pathname.startsWith(href + '/')}
					<li>
						<a
							{href}
							aria-current={active ? 'page' : undefined}
							class={cn(
								'block rounded-md px-3 py-2 text-sm transition-colors',
								active
									? 'bg-primary text-primary-foreground font-medium'
									: 'text-muted-foreground hover:bg-muted hover:text-foreground'
							)}>{s.label}</a
						>
					</li>
				{/each}
			</ul>
		</div>
	</nav>

	<div class="min-w-0 flex-1">
		{@render children()}
	</div>
</div>
