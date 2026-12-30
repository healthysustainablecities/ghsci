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
	import { cn, WIDE_SCREEN } from '#lib/utils.js';
	import { currentRun } from '#lib/workflow/currentRun.svelte.js';
	import { workflowActivity } from '#lib/workflow/activity.svelte.js';
	import { MediaQuery } from 'svelte/reactivity';
	import { ChevronDown, FolderOpen, Settings, SlidersHorizontal, X } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import * as m from '#lib/paraglide/messages.js';

	/** On a tablet, drawn as small as with a mouse, and a touch reaches around it. A phone
	 *  has fewer icons, each the full 44 px. */
	const UTILITY =
		'sm:touch-area pointer-coarse:min-h-7 pointer-coarse:min-w-7 max-sm:pointer-coarse:size-11';
	// A phone's bar has no room for every utility: two are in the "More" menu.
	const wide = new MediaQuery(WIDE_SCREEN, true);

	const projects = projectsQuery();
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
		// Navigating IS the switch: opened in the store alone, the project layout would
		// re-open the one the address still names. The section stays the same.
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
		// With no project open there is no run to show: the tab's ring and title go too.
		if (!projectStore.id) workflowActivity.clear();
		else if (projectWorkflow.data !== undefined) workflowActivity.state = projectWorkflow.data;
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
	const inPreferences = $derived(page.url.pathname.startsWith('/preferences'));
	const tabsBeside = new MediaQuery('min-width: 64rem', true);
	// The run's signals load the first time a run is seen, and they stay: they
	// have to see the run end. Every page's first download carries this bar, and
	// most visits see no run at all.
	let signals = $state(false);
	$effect(() => {
		if (workflowActivity.running) signals = true;
	});
</script>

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

<!-- `bg-card`, not the page's own `bg-background`: the bar sits above the content. -->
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
					class="text-foreground hover:bg-accent data-[state=open]:bg-accent focus-visible:ring-ring touch-area max-sm:after:inset-y-0 min-w-6 shrink-[999] rounded-md text-sm font-medium outline-hidden focus-visible:ring-2"
				>
					<span class="max-w-[14rem] truncate">{projectName}</span>
					<ChevronDown class="text-muted-foreground size-3.5 shrink-0" />
				</DropdownMenu.Trigger>
				<DropdownMenu.Content align="start" class="min-w-[16rem]">
					{#each projects.data ?? [] as p (p.project_id)}
						<DropdownMenu.Item
							onSelect={() => switchTo(p.project_id)}
							class={p.project_id === projectStore.id ? 'font-semibold' : undefined}
						>
							<span class="truncate">{p.name}</span>
						</DropdownMenu.Item>
					{/each}
					<DropdownMenu.Separator />
					<DropdownMenu.Item onSelect={() => goto('/?projects')} class="text-muted-foreground">
						<FolderOpen class="size-3.5" />
						<span>{m.topbar_all_projects()}</span>
					</DropdownMenu.Item>
					<DropdownMenu.Separator />
					<DropdownMenu.Item
						onSelect={async () => {
							const { id } = projectStore;
							// Not saved: the settings say why, and what can be done.
							await goto((await projectStore.leave()) ? '/' : settingsHref(id, 'project'));
						}}
						class="text-muted-foreground"
					>
						<X class="size-3.5" />
						<span>{m.topbar_close_project()}</span>
					</DropdownMenu.Item>
				</DropdownMenu.Content>
			</DropdownMenu.Root>

			{#if tabsBeside.current}{@render tabs()}{/if}

			{#if currentRun.current}
				<div class="flex min-w-0" data-tour={TOUR_ANCHORS.run}>
					{#await import('#lib/components/workflow/RunStatusControl.svelte') then { default: RunStatusControl }}
						{#key currentRun.current}
							{#if currentRun.current}
								<RunStatusControl run={currentRun.current} />
							{/if}
						{/key}
					{:catch}
						<!-- No page says it instead, so the bar says that it cannot. -->
						<span class="text-muted-foreground truncate text-sm">{m.run_status_failed()}</span>
					{/await}
				</div>
			{/if}
		{/if}

		<!-- Right cluster: global utilities. Page-level commands stay with the
		 surface that owns them. -->
		<div
			class="max-sm:pointer-coarse:gap-0 max-sm:pointer-coarse:-mr-2 ml-auto flex shrink-0 items-center gap-3"
			data-testid="utility-actions"
		>
			{#if projectStore.id}
				<Button
					variant="ghost"
					size="icon-sm"
					href={projectSectionHref(projectStore.id, 'settings')}
					aria-label={m.topbar_settings()}
					title={m.topbar_project_settings()}
					aria-current={activeSection === 'settings' ? 'page' : undefined}
					class={[
						UTILITY,
						activeSection === 'settings' ? 'bg-accent text-foreground' : 'text-muted-foreground'
					]}
				>
					<Settings />
				</Button>
			{/if}
			<!-- Outside the project guard: preferences are app/device settings (theme,
			 map display), so they must stay reachable with no project open — in a
			 disabled-auth deployment this is the only route to the theme switcher. -->
			{#if wide.current}
				<Button
					variant="ghost"
					size="icon-sm"
					href="/preferences"
					aria-label={m.preferences_title()}
					title={m.preferences_title()}
					aria-current={inPreferences ? 'page' : undefined}
					class={[UTILITY, inPreferences ? 'bg-accent text-foreground' : 'text-muted-foreground']}
				>
					<SlidersHorizontal />
				</Button>
				<HelpMenu />
			{:else}
				<HelpMenu more />
			{/if}
			<AccountMenu />
		</div>
	</div>
	{#if projectStore.id && !tabsBeside.current}
		{@render tabs()}
	{:else if route.projectId && !tabsBeside.current}
		<!-- A project's page keeps the tabs' room until the project is read: the page
			 under the bar would move down when they come. -->
		<div class="h-[calc(--spacing(11)+1px)] border-t" aria-hidden="true"></div>
	{/if}
	{#if navigating.to}
		<!-- The next page is being read; this one stays until it is ready. -->
		<Progress
			value={null}
			aria-label={m.app_loading()}
			class="appear-late absolute inset-x-0 -bottom-px z-10 h-0.5 rounded-none bg-transparent"
		/>
	{/if}
</header>
{#if signals}
	{#await import('#lib/components/nav/RunSignals.svelte') then { default: RunSignals }}
		<RunSignals />
	{:catch}
		<!-- Nothing to show: the tab simply keeps its own title and icon. -->
	{/await}
{/if}
