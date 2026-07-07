<script lang="ts">
	import { catalogEnumsQuery, projectsQuery } from '$lib/api/queries';
	import ProjectCreateWizard from '$lib/components/project/ProjectCreateWizard.svelte';
	import ProjectSwitcher, { type ProjectRow } from '$lib/components/project/ProjectSwitcher.svelte';
	import { Button } from '$lib/components/ui/button';
	import {
		SegmentedControl,
		type SegmentedControlItem
	} from '$lib/components/ui/segmented-control';
	import { LAS_PALMAS_CODENAME, type ProjectCreateInput } from '$lib/stores/project.svelte';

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
		/** Open the bundled example. Self-resolving in the parent (it loads the list
		 *  and reuses the seeded row), so no identity is passed. May be async —
		 *  awaited to drive the CTA's pending state. */
		onOpenExample: () => void | Promise<void>;
		/** May be async — awaited before the confirm dialog closes, so the
		 *  target's name stays available to the dialog for the whole delete. */
		onDeleteProject: (id: string, name: string) => void | Promise<void>;
	} = $props();

	const query = projectsQuery();
	const enumsQuery = catalogEnumsQuery();
	const projects = $derived((query.data ?? []) as ProjectRow[]);
	// The seeded example shows up as a normal row in Switch, so the hero CTA is a
	// duplicate once it's listed — hide it then (still shown on a fresh, empty list).
	const exampleListed = $derived(projects.some((p) => p.codename === LAS_PALMAS_CODENAME));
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

	// Prominent first-run path: open the fully-built example in one click, without
	// entering the Switch panel. Parent self-resolves the seeded row.
	let examplePending = $state(false);
	async function runExample() {
		if (examplePending) return;
		examplePending = true;
		try {
			await onOpenExample();
		} finally {
			examplePending = false;
		}
	}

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

	<!-- First-run shortcut: open the fully-built Las Palmas example in one click,
		 above the Switch/New segment so a new user never has to hunt for it. Hidden
		 only in Switch once the example is already listed there (it'd just duplicate
		 that row); the New-project view has no list, so the invite stays. -->
	{#if mode === 'create' || !exampleListed}
		<div class="space-y-1.5">
			<Button
				size="lg"
				class="w-full sm:w-auto"
				onclick={runExample}
				disabled={examplePending}
				aria-busy={examplePending}
			>
				{examplePending ? 'Opening…' : 'Open the Las Palmas example'}
			</Button>
			<p class="text-muted-foreground text-sm">
				New here? Explore a fully-built example project to see the tool working instantly.
			</p>
		</div>
	{/if}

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
		<ProjectSwitcher {currentId} {projects} {status} {onOpenProject} {onDeleteProject} />
	{:else}
		<ProjectCreateWizard {countries} {onCreateProject} />
	{/if}
</main>
