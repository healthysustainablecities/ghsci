<script lang="ts">
	import { catalogEnumsQuery, projectsQuery } from '$lib/api/queries';
	import ProjectCreateWizard from '$lib/components/project/ProjectCreateWizard.svelte';
	import ProjectSwitcher, { type ProjectRow } from '$lib/components/project/ProjectSwitcher.svelte';
	import {
		SegmentedControl,
		type SegmentedControlItem
	} from '$lib/components/ui/segmented-control';
	import { type ProjectCreateInput } from '$lib/stores/project.svelte';

	// Self-contained project picker: fetches its own list (cached/deduped via the
	// query layer) and emits the chosen action. The parent wires these to the
	// project store (open / create / example / delete) — the component stays
	// store-agnostic.
	type Identity = { id: string; name: string; codename: string };
	type ProjectMode = 'switch' | 'create';

	let {
		currentId = '',
		error = null,
		initialMode = 'switch',
		onOpenProject,
		onCreateProject,
		onOpenExample,
		onDeleteProject
	}: {
		currentId?: string;
		/** A failed open/create reason from the parent — shown inline so the user
		 *  stays in the selector instead of landing on a blank project. */
		error?: string | null;
		initialMode?: ProjectMode;
		onOpenProject: (id: string, identity: { name: string; codename: string }) => void;
		onCreateProject: (input: ProjectCreateInput) => void;
		/** Open-or-create the example; receives the existing identity (if the example
		 *  is already in the list) so the store reuses it. May be async — awaited to
		 *  drive the CTA's pending state. */
		onOpenExample: (existing?: Identity) => void | Promise<void>;
		/** May be async — awaited before the confirm dialog closes, so the
		 *  target's name stays available to the dialog for the whole delete. */
		onDeleteProject: (id: string, name: string) => void | Promise<void>;
	} = $props();

	const query = projectsQuery();
	const enumsQuery = catalogEnumsQuery();
	const projects = $derived((query.data ?? []) as ProjectRow[]);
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

	$effect(() => {
		if (mode !== initialMode && initialMode !== lastInitialMode) {
			mode = initialMode;
			lastInitialMode = initialMode;
		}
	});

	$effect(() => {
		if (status === 'ok' && projects.length === 0) mode = 'create';
	});
</script>

<main class="mx-auto max-w-2xl space-y-8 px-6 py-20">
	<div class="space-y-2">
		<h1
			class="bg-gradient-to-r from-emerald-400 via-teal-500 to-indigo-500 bg-clip-text text-4xl font-black tracking-tight text-transparent"
		>
			GHSCI
		</h1>
		<p class="text-muted-foreground">Choose a project to open, or create a new one.</p>
	</div>

	{#if error}
		<div
			role="alert"
			class="border-destructive/40 bg-destructive/10 text-destructive rounded-lg border px-4 py-3 text-sm"
		>
			{error}
		</div>
	{/if}

	<SegmentedControl
		bind:value={mode}
		items={modes}
		label="Project actions"
		class="sm:grid-cols-2"
	/>

	{#if mode === 'switch'}
		<ProjectSwitcher
			{currentId}
			{projects}
			{status}
			{onOpenProject}
			{onOpenExample}
			{onDeleteProject}
		/>
	{:else}
		<ProjectCreateWizard {countries} {onCreateProject} />
	{/if}
</main>
