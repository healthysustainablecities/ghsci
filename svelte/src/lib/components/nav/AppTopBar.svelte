<script lang="ts">
	// The shared app top bar: brand → Dashboard, an in-place project switcher, the
	// section nav (active-route highlight), and a right cluster = the per-page action
	// slot + Preferences + sync status. Lives in the root layout, so it spans every
	// route. With no project open it shows only the brand (the Dashboard renders the
	// project selector).
	import type { Component } from 'svelte';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { DropdownMenu } from 'bits-ui';
	import { ChevronDown, SlidersHorizontal } from '@lucide/svelte';
	import { cn } from '$lib/utils';
	import { projectStore } from '$lib/stores/project.svelte';
	import { projectsQuery } from '$lib/api/queries';
	import { navSections, isActive } from '$lib/nav/sections';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { StatusPill } from '$lib/components/ui/status-pill';

	type ProjectRow = { project_id: string; codename: string; name: string; created_at: string };

	const projects = projectsQuery();
	const rows = $derived((projects.data ?? []) as ProjectRow[]);

	// Mirror the settings layout's sync mapping (one sync indicator app-wide).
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

	async function switchTo(p: ProjectRow): Promise<void> {
		if (p.project_id === projectStore.id) return;
		// open() fetch-before-mutates and stays on the current route (no goto); pages
		// re-fetch via their own lastProjectId reset effects. On failure the previous
		// project stays intact, so the result is ignored.
		await projectStore.open(p.project_id, { name: p.name, codename: p.codename });
	}
</script>

<header class="bg-background flex h-12 shrink-0 items-center gap-4 border-b px-4">
	<a href="/" class="text-foreground shrink-0 text-sm font-black tracking-tight">GHSCI</a>

	{#if projectStore.id}
		<!-- Project switcher -->
		<DropdownMenu.Root>
			<DropdownMenu.Trigger
				class="text-foreground hover:bg-muted data-[state=open]:bg-muted focus-visible:ring-ring/50 flex max-w-[14rem] items-center gap-1.5 rounded-md px-2 py-1 text-sm outline-none focus-visible:ring-2"
			>
				<span class="truncate font-medium">{projectStore.config.name || 'Unnamed Project'}</span>
				<ChevronDown class="text-muted-foreground size-3.5 shrink-0" />
			</DropdownMenu.Trigger>
			<DropdownMenu.Portal>
				<DropdownMenu.Content
					align="start"
					sideOffset={6}
					class="bg-popover text-popover-foreground z-50 max-h-[70vh] min-w-[16rem] overflow-y-auto rounded-lg border p-1 shadow-md outline-none"
				>
					{#each rows as p (p.project_id)}
						<DropdownMenu.Item
							onSelect={() => switchTo(p)}
							class={cn(
								'data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer flex-col rounded-md px-2 py-1.5 text-sm',
								p.project_id === projectStore.id && 'font-semibold'
							)}
						>
							<span class="truncate">{p.name}</span>
							<span class="text-muted-foreground truncate font-mono text-[10px]">{p.codename}</span>
						</DropdownMenu.Item>
					{/each}
					<DropdownMenu.Separator class="bg-border my-1 h-px" />
					<DropdownMenu.Item
						onSelect={() => goto('/?projects')}
						class="data-highlighted:bg-accent data-highlighted:text-accent-foreground text-muted-foreground cursor-pointer rounded-md px-2 py-1.5 text-sm"
					>
						All projects…
					</DropdownMenu.Item>
				</DropdownMenu.Content>
			</DropdownMenu.Portal>
		</DropdownMenu.Root>

		<!-- Section nav -->
		<nav class="flex items-center gap-1" aria-label="Sections">
			{#each navSections as s (s.href)}
				{@const active = isActive(page.url.pathname, s)}
				{@const Icon = s.icon as Component}
				<a
					href={s.href}
					aria-label={s.label}
					aria-current={active ? 'page' : undefined}
					class={cn(
						'inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-sm transition-colors',
						active
							? 'bg-primary text-primary-foreground font-medium'
							: 'text-muted-foreground hover:bg-muted hover:text-foreground'
					)}
				>
					<Icon class="size-3.5" />
					<span class="hidden sm:inline">{s.label}</span>
				</a>
			{/each}
		</nav>

		<!-- Right cluster: per-page action slot + global controls -->
		<div class="ml-auto flex items-center gap-3">
			{@render topbar.current?.()}
			<a
				href="/preferences"
				aria-label="Preferences"
				title="Preferences"
				class="text-muted-foreground hover:bg-muted hover:text-foreground inline-flex size-7 items-center justify-center rounded-md"
			>
				<SlidersHorizontal class="size-4" />
			</a>
			<StatusPill variant={syncVariant} label={syncLabel} />
		</div>
	{/if}
</header>
