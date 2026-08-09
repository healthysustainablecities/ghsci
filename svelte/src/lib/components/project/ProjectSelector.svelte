<script lang="ts">
	import { ArrowLeft, RefreshCw } from '@lucide/svelte';
	import { catalogEnumsQuery, projectsQuery } from '$lib/api/queries';
	import ProjectCreateWizard from '$lib/components/project/ProjectCreateWizard.svelte';
	import ProjectSwitcher, { type ProjectRow } from '$lib/components/project/ProjectSwitcher.svelte';
	import TemplateGallery from '$lib/components/project/TemplateGallery.svelte';
	import { buttonVariants } from '$lib/components/ui/button';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import {
		SegmentedControl,
		type SegmentedControlItem
	} from '$lib/components/ui/segmented-control';
	import { type ProjectCreateInput } from '$lib/stores/project.svelte';
	import { cn } from '$lib/utils';

	// Self-contained project picker: fetches its own list (cached/deduped via the
	// query layer) and emits the chosen action. The parent wires these to the
	// project store (open / create / example / delete) — the component stays
	// store-agnostic.
	type ProjectMode = 'switch' | 'create';

	let {
		currentId = '',
		error = null,
		initialMode = 'switch',
		onOpenProject,
		onCreateProject,
		onInstantiateTemplate,
		onDeleteProject
	}: {
		currentId?: string;
		/** A failed open/create reason from the parent — shown inline so the user
		 *  stays in the selector instead of landing on a blank project. */
		error?: string | null;
		initialMode?: ProjectMode;
		onOpenProject: (id: string, identity: { name: string; codename: string }) => void;
		onCreateProject: (input: ProjectCreateInput) => void;
		/** Confirmed instantiation of a catalog template into a private project.
		 *  Awaited to drive the CTA's pending state. */
		onInstantiateTemplate: (input: {
			templateId: string;
			templateVersion: string;
			templateHash: string;
			projectName: string;
			idempotencyKey: string;
		}) => void | Promise<void>;
		/** May be async — awaited before the confirm dialog closes, so the
		 *  target's name stays available to the dialog for the whole delete. */
		onDeleteProject: (id: string, name: string) => void | Promise<void>;
	} = $props();

	const query = projectsQuery();
	const enumsQuery = catalogEnumsQuery();
	const projects = $derived((query.data ?? []) as ProjectRow[]);
	// First run = no projects at all. Templates are code, not rows, so there is no
	// seeded example to discount here any more: an empty list really is empty, and
	// the Switch/New tabs add nothing until the user owns something.
	const hasUserProjects = $derived(projects.length > 0);
	const countries = $derived(
		((enumsQuery.data as { countries?: { code: string; name: string }[] } | undefined)?.countries ??
			[]) as { code: string; name: string }[]
	);
	const status = $derived(query.isLoading ? 'loading' : query.isError ? 'error' : 'ok');
	const modes: SegmentedControlItem[] = [
		{ value: 'switch', label: 'Switch project' },
		{ value: 'create', label: 'New project' }
	];

	let mode = $state<ProjectMode>('switch');
	let lastInitialMode = $state<ProjectMode>('switch');

	// Instantiation is the one place a template becomes a project, and it only
	// happens after the user has seen the settings and estimates and pressed the
	// button. Running it is a separate confirm, on the project they then own.
	let instantiatePending = $state(false);
	async function instantiate(input: {
		templateId: string;
		templateVersion: string;
		templateHash: string;
		projectName: string;
		idempotencyKey: string;
	}) {
		if (instantiatePending) return;
		instantiatePending = true;
		try {
			await onInstantiateTemplate(input);
		} finally {
			instantiatePending = false;
		}
	}

	$effect(() => {
		if (mode !== initialMode && initialMode !== lastInitialMode) {
			mode = initialMode;
			lastInitialMode = initialMode;
		}
	});
</script>

<main class="mx-auto max-w-2xl space-y-8 px-6 py-20">
	<div class="space-y-2">
		<h1
			class="bg-gradient-to-r from-emerald-400 via-teal-500 to-indigo-500 bg-clip-text text-4xl font-black tracking-tight text-transparent"
		>
			GHSCI
		</h1>
		<p class="text-muted-foreground">
			{hasUserProjects
				? 'Choose a project to open, or create a new one.'
				: 'Open the example to see the tool in action, or start your own project.'}
		</p>
	</div>

	{#if error}
		<div
			role="alert"
			class="border-destructive/40 bg-destructive/10 text-destructive rounded-lg border px-4 py-3 text-sm"
		>
			{error}
		</div>
	{/if}

	{#if status === 'loading'}
		<LoadingState size="inline" message="Loading projects…" />
	{:else if status === 'error'}
		<div
			role="alert"
			class="border-destructive/40 bg-destructive/10 flex items-center justify-between gap-4 rounded-lg border px-4 py-3"
		>
			<div class="space-y-0.5">
				<p class="text-destructive text-sm font-medium">Could not connect to the API</p>
				<p class="text-muted-foreground text-xs">Check that the backend started successfully.</p>
			</div>
			<button
				type="button"
				class={cn(buttonVariants({ variant: 'outline', size: 'sm' }), 'shrink-0 gap-1.5')}
				onclick={() => void query.refetch()}
				disabled={query.isFetching}
			>
				<RefreshCw class={cn('size-3.5', query.isFetching && 'animate-spin')} />
				Retry
			</button>
		</div>
	{:else if !hasUserProjects}
		<!-- First run: lead with the example, no Switch/New tabs (a single row needs none). -->
		{#if mode === 'create'}
			<div class="space-y-4">
				<button
					type="button"
					class={cn(buttonVariants({ variant: 'ghost', size: 'sm' }), 'gap-1.5')}
					onclick={() => (mode = 'switch')}
				>
					<ArrowLeft class="size-4" /> Back
				</button>
				<ProjectCreateWizard {countries} {onCreateProject} />
			</div>
		{:else}
			<TemplateGallery pending={instantiatePending} {error} onInstantiate={instantiate} />
			<div class="text-center">
				<button
					type="button"
					class={cn(buttonVariants({ variant: 'ghost', size: 'sm' }))}
					onclick={() => (mode = 'create')}
				>
					Create your own project
				</button>
			</div>
		{/if}
	{:else}
		<!-- Returning: the tabbed switcher; the example is a "built-in" row in Switch. -->
		<SegmentedControl
			bind:value={mode}
			items={modes}
			label="Project actions"
			class="sm:grid-cols-2"
		/>

		{#if mode === 'switch'}
			<ProjectSwitcher {currentId} {projects} {status} {onOpenProject} {onDeleteProject} />
		{:else}
			<TemplateGallery pending={instantiatePending} {error} onInstantiate={instantiate} />
			<ProjectCreateWizard {countries} {onCreateProject} />
		{/if}
	{/if}
</main>
