<script lang="ts">
	// The shared app top bar: brand → Overview, an in-place project switcher, and a
	// right cluster for project settings, global utilities and background activity.
	// Analysis and Data are contextual destinations from Overview, not permanent
	// global navigation. With no project open it shows only the brand and Help.
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { projectsQuery } from '$lib/api/queries';
	import { queryKeys } from '$lib/api/queryKeys';
	import { isWorkflowTerminal, projectWorkflowStateQuery } from '$lib/api/workflow';
	import HelpMenu from '$lib/components/nav/HelpMenu.svelte';
	import RunIndicator from '$lib/components/nav/RunIndicator.svelte';
	import { projectPath, projectRouteOf } from '$lib/nav/paths';
	import { projectStore } from '$lib/stores/project.svelte';
	import { cn } from '$lib/utils';
	import { workflowActivity } from '$lib/workflow/activity.svelte';
	import { ChevronDown, FolderOpen, Plus, Settings, SlidersHorizontal, X } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { DropdownMenu } from 'bits-ui';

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
		void goto(projectPath(projectId, route.section));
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
	$effect(() => {
		const wf = projectWorkflow.data;
		const pid = projectStore.id;
		if (!wf || !pid) return;
		if (!isWorkflowTerminal(wf.status)) {
			watchedRunId = wf.workflow_run_id;
			return;
		}
		if (watchedRunId !== wf.workflow_run_id) return;
		watchedRunId = null;
		// Result values and layer geometry are content-addressed — by `result_set_id`
		// and by the `?v=<build version>` on the tile URL — so a new generation is a
		// new key, not a stale one. Invalidating them here only refetched immutable
		// bytes. Same omission as the analysis page's `invalidateWorkflowOutputs`.
		for (const key of [
			queryKeys.analysisState(pid),
			queryKeys.layers(pid),
			queryKeys.projectIndicators(pid),
			queryKeys.projectAssets(pid)
		]) {
			void qc.invalidateQueries({ queryKey: key });
		}
	});

	// The badge exists so a background run is followable from routes that do not
	// state it themselves. Analysis owns progress; the Overview now states the run
	// as its own condition, so on both the badge would be a second telling of one
	// fact on one screen.
	const statesTheRun = $derived([
		projectPath(projectStore.id),
		projectPath(projectStore.id, 'analysis')
	]);
	const showRunBadge = $derived(
		workflowActivity.running && !statesTheRun.includes(page.url.pathname)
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
							onSelect={() => switchTo(p.project_id)}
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

		<!-- Analysis and Data are intentionally reached from the project Overview. -->
	{/if}

	<!-- Right cluster: global utilities plus a cross-route background-activity
		 indicator. Page-level commands stay with the surface that owns them. -->
	<div class="ml-auto flex items-center gap-3" data-testid="utility-actions">
		{#if projectStore.id}
			{#if showRunBadge}
				<!-- Same pill the owning page shows inline (RunIndicator), so navigating
					 mid-run never changes the indicator's appearance. Shown on routes that
					 DON'T own the run so the background job is followable from anywhere. -->
				<RunIndicator
					label="Running"
					done={workflowActivity.phase?.tasks_succeeded ?? 0}
					total={workflowActivity.phase?.tasks_total ?? 0}
					data-testid="run-badge"
					title="The analysis is running in the background — click to view progress"
					onclick={() => goto(projectPath(projectStore.id, 'analysis'))}
				/>
			{/if}
			<a
				href={projectPath(projectStore.id, 'settings/general')}
				aria-label="Settings"
				title="Project settings"
				aria-current={page.url.pathname.startsWith(projectPath(projectStore.id, 'settings'))
					? 'page'
					: undefined}
				class={cn(
					'inline-flex size-7 items-center justify-center rounded-md',
					page.url.pathname.startsWith(projectPath(projectStore.id, 'settings'))
						? 'bg-primary text-primary-foreground'
						: 'text-muted-foreground hover:bg-muted hover:text-foreground'
				)}
			>
				<Settings class="size-4" />
			</a>
			<!-- TEMP legacy parity route (/parity-check) intentionally remains available
				 by direct URL, but is not exposed in application navigation. -->
			<a
				href="/preferences"
				aria-label="Preferences"
				title="Preferences"
				class="text-muted-foreground hover:bg-muted hover:text-foreground inline-flex size-7 items-center justify-center rounded-md"
			>
				<SlidersHorizontal class="size-4" />
			</a>
		{/if}
		<HelpMenu />
	</div>
</header>
