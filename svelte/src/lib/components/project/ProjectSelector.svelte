<script lang="ts">
	import { ArrowLeft, ArrowRight, Compass, RefreshCw } from '@lucide/svelte';
	import { catalogEnumsQuery, projectsQuery } from '$lib/api/queries';
	import ProjectCreateWizard from '$lib/components/project/ProjectCreateWizard.svelte';
	import ProjectSwitcher, { type ProjectRow } from '$lib/components/project/ProjectSwitcher.svelte';
	import { buttonVariants } from '$lib/components/ui/button';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import {
		SegmentedControl,
		type SegmentedControlItem
	} from '$lib/components/ui/segmented-control';
	import { LAS_PALMAS_CODENAME, type ProjectCreateInput } from '$lib/stores/project.svelte';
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
	// First run = nothing but the built-in example. The Switch/New tabs add no value
	// with a single row, so we lead with the example hero + a "create your own" path,
	// and only show the tabbed switcher once the user has a project of their own.
	const hasUserProjects = $derived(projects.some((p) => p.codename !== LAS_PALMAS_CODENAME));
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

	// Prominent first-run path: open the preconfigured example in one click, without
	// entering the Switch panel. Parent self-resolves the seeded row. The example ships
	// configured, NOT computed — it opens on "Ready to run", not on results.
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
</script>

<!-- The preconfigured Las Palmas example, presented as the primary first-run action.
	 Matches WelcomeDialog's visual language (icon chip + subtle accent + arrow button). -->
{#snippet exampleHero()}
	<div class="bg-card relative overflow-hidden rounded-2xl border p-6 shadow-sm">
		<div
			class="pointer-events-none absolute inset-x-0 top-0 h-24"
			style="
				background: radial-gradient(120% 120% at 85% -30%, color-mix(in oklch, var(--primary) 14%, transparent), transparent 60%);
				mask-image: linear-gradient(to bottom, black, transparent);"
			aria-hidden="true"
		></div>
		<div class="relative flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
			<div class="flex items-start gap-3.5">
				<div
					class="bg-foreground/[0.06] ring-border inline-flex size-11 shrink-0 items-center justify-center rounded-xl ring-1"
				>
					<Compass class="size-5" />
				</div>
				<div class="space-y-1">
					<p class="text-muted-foreground text-[0.7rem] font-semibold tracking-[0.18em] uppercase">
						New here?
					</p>
					<h2 class="text-base font-semibold tracking-tight">Explore the Las Palmas example</h2>
					<p class="text-muted-foreground max-w-prose text-sm leading-relaxed">
						A real region, already configured — open it and press Run analysis.
					</p>
				</div>
			</div>
			<button
				type="button"
				class={cn(buttonVariants({ size: 'lg' }), 'group/button shrink-0 gap-1.5')}
				onclick={runExample}
				disabled={examplePending}
				aria-busy={examplePending}
			>
				{examplePending ? 'Opening…' : 'Open example'}
				<ArrowRight class="size-4 transition-transform group-hover/button:translate-x-0.5" />
			</button>
		</div>
	</div>
{/snippet}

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
			{@render exampleHero()}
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
			{@render exampleHero()}
			<ProjectCreateWizard {countries} {onCreateProject} />
		{/if}
	{/if}
</main>
