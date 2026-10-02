<script lang="ts">
	import { catalogEnumsQuery, projectsQuery } from '#lib/api/queries.js';
	import ProjectCreateForm from '#lib/components/project/ProjectCreateForm.svelte';
	import ProjectList, { type ProjectRow } from '#lib/components/project/ProjectList.svelte';
	import TemplateCatalog from '#lib/components/project/TemplateCatalog.svelte';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { type ProjectCreateInput } from '#lib/stores/project.svelte.js';
	import { cn } from '#lib/utils.js';
	import { RefreshCw, X } from '@lucide/svelte';

	// ONE screen: what you own, then how to make a new one, then the catalog you
	// can copy from instead. No tabs and no mode — the tabbed version hid your
	// projects behind "Switch project" and the
	// template that produces them behind "New project", so "do I already have a
	// copy of this?" was a question the layout structurally could not answer, and
	// the answer got attempted in policy (block the second instantiation) instead
	// of in pixels. Templates instantiate without limit, as templates do; seeing
	// your existing copies three lines above the catalog is the whole guard.
	//
	// Self-contained: fetches its own list (cached/deduped via the query layer)
	// and emits the chosen action. The parent wires these to the project store.

	let {
		currentId = '',
		deletingTemplateIds = [],
		error = null,
		onOpenProject,
		onCreateProject,
		onInstantiateTemplate,
		onDeleteProject
	}: {
		currentId?: string;
		/** Templates whose previous project is still being deleted in the
		 *  background. Their cards stay disabled until it lands: the server refuses
		 *  instantiation during that window, so an enabled card would only produce
		 *  an error the user can do nothing about. */
		deletingTemplateIds?: string[];
		/** A failed open/create reason from the parent — shown inline so the user
		 *  stays in the selector instead of landing on a blank project. */
		error?: string | null;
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
	const hasUserProjects = $derived(projects.length > 0);
	const countries = $derived(
		((enumsQuery.data as { countries?: { code: string; name: string }[] } | undefined)?.countries ??
			[]) as { code: string; name: string }[]
	);
	const status = $derived(query.isLoading ? 'loading' : query.isError ? 'error' : 'ok');

	// Template id -> the project this user already has from it. The server allows
	// exactly one per owner, so the card can open it instead of offering a second
	// and collecting a 409. The list is newest-first and later keys win, so a
	// database still holding duplicates resolves to the OLDEST — the same one the
	// server's own lookup picks.
	const owned = $derived(
		Object.fromEntries(
			projects
				.filter((p) => p.origin_template_id)
				.map((p) => [
					p.origin_template_id as string,
					{ project_id: p.project_id, name: p.name, codename: p.codename }
				])
		)
	);

	// The parent owns the error text; dismissing is local. Keyed on the message
	// rather than a boolean, so a NEW failure shows even if the last was
	// dismissed, and no effect is needed to reset it.
	let dismissed = $state<string | null>(null);
	const visibleError = $derived(error && error !== dismissed ? error : null);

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
</script>

<main class="mx-auto max-w-2xl space-y-6 px-6 py-12">
	<h1
		class="bg-gradient-to-r from-emerald-400 via-teal-500 to-indigo-500 bg-clip-text text-3xl font-black tracking-tight text-transparent"
	>
		GHSCI
	</h1>

	{#if visibleError}
		<div
			role="alert"
			class="border-destructive/40 bg-destructive/10 text-destructive flex items-start gap-3 rounded-lg border px-4 py-3 text-sm"
		>
			<span class="flex-1">{visibleError}</span>
			<button
				type="button"
				class="text-destructive/70 hover:text-destructive shrink-0"
				aria-label="Dismiss"
				onclick={() => (dismissed = visibleError)}
			>
				<X class="size-4" />
			</button>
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
	{:else}
		<!-- Every block on this screen is a heading naming a job, then the one
			 component that does it — same markup, same order, so the three jobs read
			 as three answers to "what now?" rather than as three unrelated cards.
			 The catalog carries its own heading because it renders NOTHING when a
			 deployment ships no templates, and a heading over nothing is a lie. -->
		{#if hasUserProjects}
			<section class="space-y-2" aria-labelledby="projects-heading">
				<h2 id="projects-heading" class="text-sm font-semibold tracking-tight">
					Continue a project
				</h2>
				<ProjectList {currentId} {projects} {onOpenProject} {onDeleteProject} />
			</section>
		{/if}

		<!-- Defining your own area comes before the catalog: it is the tool's actual
			 job, and the catalog is the demo of it. -->
		<section class="space-y-2" aria-labelledby="scratch-heading">
			<h2 id="scratch-heading" class="text-sm font-semibold tracking-tight">
				Define your own study area
			</h2>
			<ProjectCreateForm {countries} {onCreateProject} />
		</section>

		<TemplateCatalog
			pending={instantiatePending}
			{owned}
			{deletingTemplateIds}
			onInstantiate={instantiate}
			onOpen={onOpenProject}
		/>
	{/if}
</main>
