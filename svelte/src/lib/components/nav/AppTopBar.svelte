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
	import { ChevronDown, FolderOpen, Plus, SlidersHorizontal, X } from '@lucide/svelte';
	import { cn } from '$lib/utils';
	import { projectStore } from '$lib/stores/project.svelte';
	import { projectsQuery } from '$lib/api/queries';
	import { projectIndicatorsQuery } from '$lib/api/indicators';
	import { analysisStateQuery, resultsViewable } from '$lib/api/analysis';
	import { runProgressQuery } from '$lib/api/layers';
	import { runProgressCount, liveFromSteps } from '$lib/api/runProgress';
	import { navSections, isActive, type NavSection } from '$lib/nav/sections';
	import { topbar } from '$lib/stores/topbar.svelte';
	import { activeRun } from '$lib/stores/activeRun.svelte';
	import RunIndicator from '$lib/components/nav/RunIndicator.svelte';
	import HelpMenu from '$lib/components/nav/HelpMenu.svelte';
	import { StatusPill } from '$lib/components/ui/status-pill';

	type ProjectRow = { project_id: string; codename: string; name: string; created_at: string };

	const projects = projectsQuery();
	const rows = $derived((projects.data ?? []) as ProjectRow[]);

	// Gate the Results section: available ONLY when a current indicator run produced
	// renderable results (stale/missing/running → locked; the route also redirects).
	// Reuses the SAME cached queries (['project-indicators', id] + ['analysis-state',
	// id]) the Dashboard / Results / Indicators pages already populate — TanStack
	// dedups by key, so the bar is another reader, not a new fetch. Re-keys on
	// project switch; the +layout bridges invalidate analysis-state on settings save
	// (auto-lock when stale) and both on run completion (auto-unlock when current).
	const indicators = projectIndicatorsQuery(() => projectStore.id);
	const analysis = analysisStateQuery(() => projectStore.id);
	const resultsReady = $derived(resultsViewable(indicators.data?.items ?? [], analysis.data));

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

	// The page that OWNS the running run shows its own inline progress (the update /
	// refresh button, or Explore's building view), so the global badge would be a
	// duplicate there — show it only on OTHER routes (cross-route tracking).
	const RUN_OWNER_ROUTES: Record<string, string[]> = {
		indicator_only: ['/indicators'],
		analysis: ['/indicators', '/results'],
		report_only: ['/indicators'],
		apply: ['/explore', '/data'],
		partial_apply: ['/explore', '/data']
	};
	const showRunBadge = $derived(
		activeRun.running && !(RUN_OWNER_ROUTES[activeRun.kind ?? ''] ?? []).includes(page.url.pathname)
	);

	// Badge progress via the SAME shared definition the owning pages use — the
	// authoritative read-model (`indicators`, polled live during a compute) for
	// indicator runs, task steps for applies. So the badge can never disagree with
	// the page's bar.
	const runProgress = runProgressQuery(() => activeRun.runId);
	const badgeProgress = $derived(
		runProgressCount({
			kind: activeRun.kind,
			items: indicators.data?.items ?? [],
			live: liveFromSteps(runProgress.data?.steps),
			taskCounts: runProgress.data?.task_counts,
			running: activeRun.running
		})
	);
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
						</DropdownMenu.Item>
					{/each}
					<DropdownMenu.Separator class="bg-border my-1 h-px" />
					<DropdownMenu.Item
						onSelect={() => goto('/?projects')}
						class="data-highlighted:bg-accent data-highlighted:text-accent-foreground text-muted-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
					>
						<FolderOpen class="size-3.5" />
						<span>Switch project…</span>
					</DropdownMenu.Item>
					<DropdownMenu.Item
						onSelect={() => goto('/?new-project')}
						class="data-highlighted:bg-accent data-highlighted:text-accent-foreground text-muted-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
					>
						<Plus class="size-3.5" />
						<span>New project…</span>
					</DropdownMenu.Item>
					<DropdownMenu.Separator class="bg-border my-1 h-px" />
					<DropdownMenu.Item
						onSelect={() => {
							projectStore.close();
							goto('/');
						}}
						class="data-highlighted:bg-accent data-highlighted:text-accent-foreground text-muted-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
					>
						<X class="size-3.5" />
						<span>Close project</span>
					</DropdownMenu.Item>
				</DropdownMenu.Content>
			</DropdownMenu.Portal>
		</DropdownMenu.Root>

		<!-- Section nav. Results is gated: disabled until the project has a renderable
			 indicator result, since it would otherwise open an empty page. -->
		<nav class="flex items-center gap-1" aria-label="Sections">
			{#each navSections as s (s.href)}
				{@const active = isActive(page.url.pathname, s)}
				{@const Icon = s.icon as Component}
				{@const locked = s.href === '/results' && !resultsReady}
				{#if locked}
					<span
						aria-disabled="true"
						title="Compute indicators to view results"
						class="text-muted-foreground/40 inline-flex cursor-not-allowed items-center gap-1.5 rounded-md px-2.5 py-1 text-sm"
					>
						{@render sectionBody(s, Icon)}
					</span>
				{:else}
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
						{@render sectionBody(s, Icon)}
					</a>
				{/if}
			{/each}
		</nav>
	{/if}

	<!-- Right cluster: Help is always reachable (even with no project open); the
		 run badge + page-action slot + sync controls show only with a project. -->
	<div class="ml-auto flex items-center gap-3">
		{#if projectStore.id}
			{#if showRunBadge}
				<!-- Same pill the owning page shows inline (RunIndicator), so navigating
					 mid-run never changes the indicator's appearance. Shown on routes that
					 DON'T own the run so the background job is followable from anywhere. -->
				<RunIndicator
					label={activeRun.label}
					done={badgeProgress.count}
					total={badgeProgress.total}
					data-testid="run-badge"
					title="A computation is running in the background — click to view progress"
					onclick={() =>
						goto(
							activeRun.kind === 'apply' || activeRun.kind === 'partial_apply'
								? '/explore'
								: '/indicators'
						)}
				/>
			{/if}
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
		{/if}
		<HelpMenu />
	</div>
</header>

<!-- Shared inner content for a section item — same markup whether it renders as a
	 link (enabled) or a disabled span (Results, gated). -->
{#snippet sectionBody(s: NavSection, Icon: Component)}
	<Icon class="size-3.5" />
	<span class="hidden sm:inline">{s.label}</span>
{/snippet}
