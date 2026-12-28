<script lang="ts">
	// The shared app top bar: brand → app root, the open project (a menu that switches
	// it), its pages as tabs, the run's status, and a right cluster for project settings
	// and global utilities. Below 1024 px the tabs are a row of their own. With no
	// project open it shows only the brand and the utilities.
	import { goto } from '$app/navigation';
	import { navigating, page } from '$app/state';
	import { analysisStateQuery } from '#lib/api/analysis.js';
	import { refreshAfterPhases } from '#lib/api/afterPhase.svelte.js';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { projectsQuery } from '#lib/api/queries.js';
	import { projectWorkflowStateQuery } from '#lib/api/workflow.js';
	import HelpMenu from '#lib/components/nav/HelpMenu.svelte';
	import AccountMenu from '#lib/components/nav/AccountMenu.svelte';
	import { projectRouteOf, settingsHref } from '#lib/nav/paths.js';
	import { TOUR_ANCHORS } from '#lib/onboarding/tourAnchors.js';
	import {
		activeProjectSection,
		projectSectionHref,
		projectSwitchHref,
		projectTabs
	} from '#lib/nav/sections.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { cn } from '#lib/utils.js';
	import { currentRun } from '#lib/workflow/currentRun.svelte.js';
	import { workflowActivity } from '#lib/workflow/activity.svelte.js';
	import { MediaQuery } from 'svelte/reactivity';
	import { ChevronDown, FolderOpen, Settings, SlidersHorizontal, X } from '@lucide/svelte';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import * as m from '#lib/paraglide/messages.js';

	type ProjectRow = { project_id: string; codename: string; name: string; created_at: string };

	const projects = projectsQuery();
	const rows = $derived((projects.data ?? []) as ProjectRow[]);

	const projectName = $derived(projectStore.config.name || m.project_unnamed());

	// Where we are, read from the ADDRESS. The project layout treats the URL as its
	// only input and the store TRAILS it, so mid-switch the store still holds the
	// previous project — comparing against it here would swallow a click on the
	// project you came from.
	const route = $derived(projectRouteOf(page.url.pathname));

	function switchTo(projectId: string): void {
		// The project on its way, if there is one: the last choice counts.
		const heading = projectRouteOf((navigating.to?.url ?? page.url).pathname).projectId;
		if (projectId === heading) return;
		// Navigating IS the switch. This used to call projectStore.open() and stay
		// put; the layout's URL→store effect then saw the address still naming the
		// OLD project and re-opened it, so the switch silently undid itself. Same
		// section, new project: Overview stays Overview, Analysis stays Analysis.
		void goto(projectSwitchHref(page.url.pathname, projectId));
	}

	// The ONE workflow poll that survives navigation (same cache key as the
	// dashboard/analysis pages' — TanStack dedups, so the bar is another reader,
	// not a second fetch). It feeds the app-wide activity store the query
	// refetch gates read, and refreshes the project's data as its phases end:
	// here and nowhere else, so every page is refreshed alike.
	const projectWorkflow = projectWorkflowStateQuery(() => projectStore.id || null);
	$effect(() => {
		// undefined = not yet resolved (initial load / key change): keep what we
		// have rather than blanking the app-wide signal. null = the server said
		// "no workflow", which IS a real answer.
		if (projectWorkflow.data !== undefined) workflowActivity.state = projectWorkflow.data;
	});
	refreshAfterPhases(
		() => projectStore.id || null,
		() => projectWorkflow.data
	);

	// A project without data has no Data page. Until that is known its tab only holds its
	// place. The run's owner makes this read on every page: here it is not a second one.
	const analysis = analysisStateQuery(() => projectStore.id);
	const analysisFailure = lastFailure(analysis);
	const hasData = $derived(analysis.data?.has_data ?? (analysisFailure.current ? true : null));
	const shownTabs = $derived(projectTabs.filter(({ id }) => id !== 'data' || hasData !== false));

	const activeSection = $derived(activeProjectSection(page.url.pathname, route.projectId));
	const tabsBeside = new MediaQuery('min-width: 64rem', true);
	// The run's signals load the first time a run is seen, and they stay: they
	// have to see the run end. Every page's first download carries this bar, and
	// most visits see no run at all.
	let signals = $state(false);
	$effect(() => {
		if (workflowActivity.running) signals = true;
	});
</script>

<!-- A surface, not the canvas: on `bg-background` the bar was the exact colour of
	 the page behind it and only its bottom border proved it existed. `bg-card`
	 makes it chrome that sits above the content, in both themes. -->
{#snippet tabs()}
	<nav
		aria-label={m.topbar_project_pages()}
		class="flex h-12 shrink-0 max-lg:h-[calc(--spacing(11)+1px)] max-lg:border-t"
	>
		{#each shownTabs as { id, label } (id)}
			<a
				href={projectSectionHref(projectStore.id, id)}
				aria-current={activeSection === id ? 'page' : undefined}
				class={cn(
					'text-muted-foreground hover:text-foreground aria-[current=page]:text-foreground aria-[current=page]:border-foreground focus-visible:ring-ring flex items-center justify-center border-y-2 border-transparent px-3 text-sm font-medium outline-hidden focus-visible:ring-2 focus-visible:ring-inset aria-[current=page]:border-t-transparent max-lg:flex-1',
					id === 'data' && hasData === null && 'invisible'
				)}
			>
				{label()}
			</a>
		{/each}
	</nav>
{/snippet}

<header class="bg-card relative shrink-0 border-b">
	<div class="flex h-12 items-center gap-2 px-4 sm:gap-4">
		<!-- On a phone, an open project's name needs the room; its menu leads to all projects. -->
		<a
			href="/"
			class={cn(
				'text-foreground shrink-0 text-sm font-black tracking-tight',
				projectStore.id && 'max-sm:hidden'
			)}
		>
			GHSCI
		</a>

		{#if projectStore.id}
			<DropdownMenu.Root>
				<DropdownMenu.Trigger
					size="sm"
					aria-label={m.topbar_switch_project_from({ name: projectName })}
					title={m.topbar_switch_project()}
					class="text-foreground hover:bg-accent data-[state=open]:bg-accent focus-visible:ring-ring touch-area min-w-0 shrink rounded-md text-sm font-medium outline-hidden focus-visible:ring-2"
				>
					<span class="max-w-[14rem] truncate">{projectName}</span>
					<ChevronDown class="text-muted-foreground size-3.5 shrink-0" />
				</DropdownMenu.Trigger>
				<DropdownMenu.Content
					align="start"
					sideOffset={6}
					class="bg-popover text-popover-foreground z-50 min-w-[16rem] rounded-lg border p-1 shadow-md outline-hidden"
				>
					{#each rows as p (p.project_id)}
						<DropdownMenu.Item
							onSelect={() => switchTo(p.project_id)}
							class={cn(
								'data-highlighted:bg-accent data-highlighted:text-accent-foreground cursor-pointer rounded-md px-2 py-1.5 text-sm',
								p.project_id === projectStore.id && 'font-semibold'
							)}
						>
							<span class="truncate">{p.name}</span>
						</DropdownMenu.Item>
					{/each}
					<DropdownMenu.Separator />
					<!-- One entry, because there is one destination. "Switch project…"
						 and "New project…" were two labels for the same screen back when
						 that screen had a tab each; the picker carries projects, the
						 template catalog and the blank-project form together now. -->
					<DropdownMenu.Item
						onSelect={() => goto('/?projects')}
						class="data-highlighted:bg-accent data-highlighted:text-accent-foreground text-muted-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
					>
						<FolderOpen class="size-3.5" />
						<span>{m.topbar_all_projects()}</span>
					</DropdownMenu.Item>
					<DropdownMenu.Separator />
					<DropdownMenu.Item
						onSelect={async () => {
							const { id } = projectStore;
							// Not saved: the settings say why, and what can be done.
							await goto((await projectStore.leave()) ? '/' : settingsHref(id, 'general'));
						}}
						class="data-highlighted:bg-accent data-highlighted:text-accent-foreground text-muted-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
					>
						<X class="size-3.5" />
						<span>{m.topbar_close_project()}</span>
					</DropdownMenu.Item>
				</DropdownMenu.Content>
			</DropdownMenu.Root>

			{#if tabsBeside.current}{@render tabs()}{/if}

			{#if currentRun.current}
				<div class="flex min-w-0 max-sm:shrink-0" data-tour={TOUR_ANCHORS.run}>
					{#await import('#lib/components/workflow/RunStatusControl.svelte') then { default: RunStatusControl }}
						{#key currentRun.current}
							{#if currentRun.current}
								<RunStatusControl
									run={currentRun.current}
									commands={activeSection !== 'overview'}
								/>
							{/if}
						{/key}
					{:catch}
						<!-- The page's own status still says how the run stands. -->
					{/await}
				</div>
			{/if}
		{/if}

		<!-- Right cluster: global utilities. Page-level commands stay with the
		 surface that owns them. -->
		<div class="ml-auto flex items-center gap-3" data-testid="utility-actions">
			{#if projectStore.id}
				<a
					href={projectSectionHref(projectStore.id, 'settings')}
					aria-label={m.topbar_settings()}
					title={m.topbar_project_settings()}
					aria-current={activeSection === 'settings' ? 'page' : undefined}
					class={cn(
						'touch-area inline-flex size-7 items-center justify-center rounded-md',
						activeSection === 'settings'
							? 'bg-primary text-primary-foreground'
							: 'text-muted-foreground hover:bg-accent hover:text-accent-foreground'
					)}
				>
					<Settings class="size-4" />
				</a>
			{/if}
			<!-- Outside the project guard: preferences are app/device settings (theme,
			 map display), so they must stay reachable with no project open — in a
			 disabled-auth deployment this is the only route to the theme switcher. -->
			<a
				href="/preferences"
				aria-label={m.preferences_title()}
				title={m.preferences_title()}
				aria-current={page.url.pathname.startsWith('/preferences') ? 'page' : undefined}
				class="text-muted-foreground hover:bg-accent hover:text-accent-foreground touch-area inline-flex size-7 items-center justify-center rounded-md"
			>
				<SlidersHorizontal class="size-4" />
			</a>
			<HelpMenu />
			<AccountMenu />
		</div>
	</div>
	{#if projectStore.id && !tabsBeside.current}{@render tabs()}{/if}
	{#if navigating.to}
		<!-- The next page is being read; this one stays until it is ready. -->
		<div class="appear-late absolute inset-x-0 -bottom-px z-10 h-0.5 overflow-hidden">
			<div
				role="progressbar"
				aria-label={m.app_loading()}
				class="bg-primary animate-progress-indeterminate absolute inset-y-0 w-2/5"
			></div>
		</div>
	{/if}
</header>
{#if signals}
	{#await import('#lib/components/nav/RunSignals.svelte') then { default: RunSignals }}
		<RunSignals />
	{:catch}
		<!-- Nothing to show: the tab simply keeps its own title and icon. -->
	{/await}
{/if}
