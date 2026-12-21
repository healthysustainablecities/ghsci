<script lang="ts">
	// The shared app top bar: brand → app root, the project NAME → that project's
	// Overview, a chevron beside it for switching, and a right cluster for project
	// settings, global utilities and background activity.
	//
	// Name and chevron are two controls, not one. As a single dropdown trigger the
	// Overview had no labelled address anywhere in the chrome: from Settings, Data or
	// Analysis the only way back was the brand, which points at `/` and arrives at
	// the Overview only via the resume pointer — and that pointer names whichever
	// project was opened LAST, so in two tabs it can land you in the other one's.
	// Analysis and Data are contextual destinations from Overview, not permanent
	// global navigation. With no project open it shows only the brand and Help.
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { projectsQuery } from '#lib/api/queries.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import { isWorkflowTerminal, projectWorkflowStateQuery } from '#lib/api/workflow.js';
	import HelpMenu from '#lib/components/nav/HelpMenu.svelte';
	import AccountMenu from '#lib/components/nav/AccountMenu.svelte';
	import { projectPath, projectRouteOf } from '#lib/nav/paths.js';
	import { TOUR_ANCHORS } from '#lib/onboarding/tourAnchors.js';
	import {
		activeProjectSection,
		projectSectionHref,
		projectSwitchHref
	} from '#lib/nav/sections.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { cn, WIDE_SCREEN } from '#lib/utils.js';
	import { workflowActivity } from '#lib/workflow/activity.svelte.js';
	import { activePhase } from '#lib/workflow/phase.js';
	import { MediaQuery } from 'svelte/reactivity';
	import { ChevronDown, FolderOpen, Settings, SlidersHorizontal, X } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import * as m from '#lib/paraglide/messages.js';

	type ProjectRow = { project_id: string; codename: string; name: string; created_at: string };

	const projects = projectsQuery();
	const rows = $derived((projects.data ?? []) as ProjectRow[]);

	// Where we are, read from the ADDRESS. The project layout treats the URL as its
	// only input and the store TRAILS it, so mid-switch the store still holds the
	// previous project — comparing against it here would swallow a click on the
	// project you came from.
	const route = $derived(projectRouteOf(page.url.pathname));

	function switchTo(projectId: string): void {
		if (projectId === route.projectId) return;
		// Navigating IS the switch. This used to call projectStore.open() and stay
		// put; the layout's URL→store effect then saw the address still naming the
		// OLD project and re-opened it, so the switch silently undid itself. Same
		// section, new project: Overview stays Overview, Analysis stays Analysis.
		void goto(projectSwitchHref(page.url.pathname, projectId));
	}

	// The ONE workflow poll that survives navigation (same cache key as the
	// dashboard/analysis pages' — TanStack dedups, so the bar is another reader,
	// not a second fetch). It feeds the app-wide activity store the query
	// refetch gates read, and fires the scoped invalidation when a run this
	// shell watched reaches terminal — so a run started from the dashboard
	// refreshes every read model even if no page-level effect is mounted.
	const projectWorkflow = projectWorkflowStateQuery(() => projectStore.id || null);
	const qc = useQueryClient();
	$effect(() => {
		// undefined = not yet resolved (initial load / key change): keep what we
		// have rather than blanking the app-wide signal. null = the server said
		// "no workflow", which IS a real answer.
		if (projectWorkflow.data !== undefined) workflowActivity.state = projectWorkflow.data;
	});
	let watchedRunId: string | null = null;
	let watchedPhase: string | undefined;
	$effect(() => {
		const wf = projectWorkflow.data;
		const pid = projectStore.id;
		if (!wf || !pid) return;
		if (!isWorkflowTerminal(wf.status)) {
			// What a phase published is in the heavy reads: their next poll may be 5 s
			// away, and until then a page would call it not computed.
			const phase = activePhase(wf.phases ?? [])?.phase_key;
			if (watchedRunId === wf.workflow_run_id && phase !== watchedPhase) {
				void qc.invalidateQueries({ queryKey: queryKeys.projectWorkspace(pid) });
				void qc.invalidateQueries({ queryKey: queryKeys.analysisState(pid) });
			}
			watchedRunId = wf.workflow_run_id;
			watchedPhase = phase;
			return;
		}
		if (watchedRunId !== wf.workflow_run_id) return;
		watchedRunId = null;
		// Result values and layer geometry are content-addressed — by `result_set_id`
		// and by the `?v=<build version>` on the tile URL — so a new generation is a
		// new key, not a stale one. Invalidating them here only refetched immutable
		// bytes. Same omission as the workflow controller's `invalidateOutputs`.
		for (const key of [
			queryKeys.projectWorkspace(pid),
			queryKeys.analysisState(pid),
			queryKeys.layers(pid),
			queryKeys.projectIndicators(pid),
			queryKeys.projectAssets(pid)
		]) {
			void qc.invalidateQueries({ queryKey: key });
		}
	});

	// The run's status chip, on every project page but the Overview, which states
	// the run as its own condition. On a phone it shrinks to its dot, and on
	// Analysis the map's pill carries it.
	const activeSection = $derived(activeProjectSection(page.url.pathname, projectStore.id));
	const wide = new MediaQuery(WIDE_SCREEN, true);
	// One live region for the run: on a phone the Analysis map's pill carries it.
	const showChip = $derived(
		!!projectStore.id &&
			activeSection !== 'overview' &&
			(activeSection !== 'analysis' || wide.current)
	);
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
<header class="bg-card flex h-12 shrink-0 items-center gap-4 border-b px-4">
	<a href="/" class="text-foreground shrink-0 text-sm font-black tracking-tight">GHSCI</a>

	{#if projectStore.id}
		<!-- Project home + switcher. `Root` renders no element of its own, so the two
			 controls need a wrapper — as direct children of the header they would be
			 pushed apart by its `gap-4` and read as unrelated. -->
		<DropdownMenu.Root>
			<div class="flex min-w-0 items-center">
				<a
					href={projectPath(projectStore.id)}
					aria-current={activeSection === 'overview' ? 'page' : undefined}
					class="text-foreground hover:bg-accent focus-visible:ring-ring max-w-[14rem] truncate rounded-md px-2 py-1 text-sm font-medium outline-hidden focus-visible:ring-2"
				>
					{projectStore.config.name || m.project_unnamed()}
				</a>
				<DropdownMenu.Trigger
					aria-label={m.topbar_switch_project()}
					title={m.topbar_switch_project()}
					class="text-muted-foreground hover:bg-accent hover:text-accent-foreground data-[state=open]:bg-accent focus-visible:ring-ring inline-flex size-6 shrink-0 items-center justify-center rounded-md outline-hidden focus-visible:ring-2"
				>
					<ChevronDown class="size-3.5" />
				</DropdownMenu.Trigger>
			</div>
			<DropdownMenu.Content
				align="end"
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
					onSelect={() => {
						projectStore.close();
						goto('/');
					}}
					class="data-highlighted:bg-accent data-highlighted:text-accent-foreground text-muted-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
				>
					<X class="size-3.5" />
					<span>{m.topbar_close_project()}</span>
				</DropdownMenu.Item>
			</DropdownMenu.Content>
		</DropdownMenu.Root>

		{#if showChip}
			<div class="flex min-w-0" data-tour={TOUR_ANCHORS.run}>
				{#await import('#lib/components/nav/TopBarRunChip.svelte') then { default: TopBarRunChip }}
					<TopBarRunChip wide={wide.current} />
				{:catch}
					<!-- No chip: the page's own status still says how the run stands. -->
				{/await}
			</div>
		{/if}

		<!-- Analysis and Data are intentionally reached from the project Overview. -->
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
					'inline-flex size-7 items-center justify-center rounded-md',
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
			class="text-muted-foreground hover:bg-accent hover:text-accent-foreground inline-flex size-7 items-center justify-center rounded-md"
		>
			<SlidersHorizontal class="size-4" />
		</a>
		<HelpMenu />
		<AccountMenu />
	</div>
</header>
{#if signals}
	{#await import('#lib/components/nav/RunSignals.svelte') then { default: RunSignals }}
		<RunSignals />
	{:catch}
		<!-- Nothing to show: the tab simply keeps its own title and icon. -->
	{/await}
{/if}
