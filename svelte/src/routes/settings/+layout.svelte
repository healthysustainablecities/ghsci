<script lang="ts">
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { settingsSections } from '$lib/settings/sections';
	import { projectStore } from '$lib/stores/project.svelte';
	import { cn } from '$lib/utils';
	import type { Snippet } from 'svelte';

	let { children }: { children: Snippet } = $props();

	// Settings edit the current project's draft — there must be one. With no
	// project open (e.g. a deep-link before selecting), bounce to the root
	// route, which renders the ProjectSelector.
	$effect(() => {
		if (!projectStore.id) goto('/');
	});
</script>

<div class="mx-auto flex max-w-6xl gap-8 px-6 py-10">
	<nav class="w-52 shrink-0 space-y-6" aria-label="Settings sections">
		<div>
			<a href="/" class="text-muted-foreground hover:text-foreground mb-4 inline-block text-sm"
				>&larr; Dashboard</a
			>
			<div class="mt-2 space-y-1">
				<h2 class="text-foreground text-lg font-bold tracking-tight truncate">
					{projectStore.config.name || 'Unnamed Project'}
				</h2>
				<p class="text-muted-foreground text-xs font-mono truncate">
					{projectStore.config.codename || 'no-codename'}
				</p>
			</div>
		</div>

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

		<!-- Sync Status Indicator -->
		<div class="border-t pt-4 text-xs">
			<div class="flex items-center gap-2">
				{#if projectStore.syncStatus === 'synced'}
					<span class="h-2 w-2 rounded-full bg-emerald-500 animate-pulse"></span>
					<span class="text-muted-foreground">Changes saved</span>
				{:else if projectStore.syncStatus === 'saving'}
					<span class="h-2 w-2 rounded-full bg-amber-500 animate-ping"></span>
					<span class="text-muted-foreground font-medium">Autosaving…</span>
				{:else}
					<span class="h-2 w-2 rounded-full bg-destructive"></span>
					<span class="text-destructive font-medium">Sync error</span>
				{/if}
			</div>
		</div>
	</nav>

	<div class="min-w-0 flex-1">
		{@render children()}
	</div>
</div>
