<script lang="ts">
	import { goto, pushState, replaceState } from '$app/navigation';
	import { page } from '$app/state';
	import { Plus, Search } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { toast } from 'svelte-sonner';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { catalogEnumsQuery, projectCardsQuery, templatesQuery } from '#lib/api/queries.js';
	import { duplicateProject, renameProject } from '#lib/api/projectActions.js';
	import { problemMessage } from '#lib/api/submit.js';
	import ChoiceGroup from '#lib/components/settings/ChoiceGroup.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Segmented } from '#lib/components/ui/segmented/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import { projectPath } from '#lib/nav/paths.js';
	import * as m from '#lib/paraglide/messages.js';
	import { onboardingStore } from '#lib/stores/onboarding.svelte.js';
	import type { ProjectCreateInput } from '#lib/stores/project.svelte.js';
	import { projectStatus, type Condition } from '#lib/workflow/vocabulary.js';
	import ExampleCard, { type ExampleTemplate } from './ExampleCard.svelte';
	import ProjectCard, { type ProjectCardData } from './ProjectCard.svelte';
	import ProjectCreateForm from './ProjectCreateForm.svelte';

	// The projects page (`/`): every project as a card, newest activity first (the
	// server orders them), with a status filter and a search; the built-in example
	// as a row above them; and New project. With no projects at all, the create
	// form and the example take the whole page instead.
	//
	// Self-contained: it reads its own queries and runs rename and duplicate
	// itself. Creating, copying the example and deleting are reported to the page,
	// which owns where each one navigates and the delete's template bookkeeping.

	type Filter = 'all' | 'ok' | 'busy' | 'attention' | 'none';
	type InstantiateInput = {
		templateId: string;
		templateVersion: string;
		templateHash: string;
		projectName: string;
		idempotencyKey: string;
	};

	let {
		deletingTemplateIds = [],
		error = null,
		onCreateProject,
		onInstantiateTemplate,
		onDeleteProject
	}: {
		/** Templates whose previous copy is still being deleted: the server refuses
		 *  a new copy until that lands. */
		deletingTemplateIds?: string[];
		/** A failed create or copy, from the page. */
		error?: string | null;
		onCreateProject: (
			input: ProjectCreateInput,
			options: { drawBoundary: boolean }
		) => void | Promise<void>;
		onInstantiateTemplate: (input: InstantiateInput) => void | Promise<void>;
		onDeleteProject: (id: string, name: string) => void | Promise<void>;
	} = $props();

	const queryClient = useQueryClient();
	const cardsQuery = projectCardsQuery();
	const enumsQuery = catalogEnumsQuery();
	const templateQuery = templatesQuery();

	const cards = $derived((cardsQuery.data ?? []) as ProjectCardData[]);
	// The example row sits above the cards, so the page waits for both: the row
	// arriving after the grid would push every card down.
	const cardsFailure = lastFailure(cardsQuery);
	const loading = $derived(
		(cardsQuery.isLoading && !cardsFailure.current) || templateQuery.isLoading
	);
	const example = $derived(
		((templateQuery.data ?? []) as ExampleTemplate[])[0] ?? (null as ExampleTemplate | null)
	);
	const countries = $derived(
		((enumsQuery.data as { countries?: { code: string; name: string }[] } | undefined)?.countries ??
			[]) as { code: string; name: string }[]
	);
	const countryNames = $derived(new Map(countries.map((c) => [c.code, c.name])));
	const countryName = (code: string | null | undefined) =>
		code ? (countryNames.get(code) ?? null) : null;

	// The project this user already copied the example into: its card opens that
	// copy instead of offering a second. Newest first, so a database still holding
	// duplicates resolves to the oldest, as the server's own lookup does.
	const ownedExample = $derived(
		cards.findLast((card) => example && card.origin_template_id === example.id) ?? null
	);

	// --- Filter and search ------------------------------------------------------

	let filter = $state<Filter>('all');
	let query = $state('');
	let searchInput = $state<HTMLInputElement | null>(null);

	const BUCKET: Record<Condition, Exclude<Filter, 'all'>> = {
		ok: 'ok',
		busy: 'busy',
		attention: 'attention',
		error: 'attention',
		none: 'none'
	};
	const fold = (text: string) =>
		text
			.normalize('NFD')
			.replace(/\p{Diacritic}/gu, '')
			.toLowerCase();
	const searched = $derived.by(() => {
		const needle = fold(query.trim());
		if (!needle) return cards;
		return cards.filter((card) =>
			fold(`${card.name} ${countryName(card.country_code) ?? ''}`).includes(needle)
		);
	});
	const bucketOf = (card: ProjectCardData) =>
		BUCKET[projectStatus(card.status, card.missing_data).condition];
	const shown = $derived(
		filter === 'all' ? searched : searched.filter((card) => bucketOf(card) === filter)
	);
	const filters = $derived.by(() => {
		const count = (bucket: Filter) =>
			bucket === 'all' ? searched.length : searched.filter((c) => bucketOf(c) === bucket).length;
		return [
			{ value: 'all', label: m.projects_filter_all(), count: count('all') },
			{ value: 'ok', label: m.projects_filter_ok(), count: count('ok') },
			{ value: 'busy', label: m.projects_filter_busy(), count: count('busy') },
			{ value: 'attention', label: m.projects_filter_attention(), count: count('attention') },
			{ value: 'none', label: m.projects_filter_none(), count: count('none') }
		] as const;
	});
	const noMatchText = $derived(
		query.trim()
			? m.projects_no_match({ query: query.trim() })
			: {
					all: '',
					ok: m.projects_none_ok(),
					busy: m.projects_none_busy(),
					attention: m.projects_none_attention(),
					none: m.projects_none_none()
				}[filter]
	);

	function clearFilters() {
		query = '';
		filter = 'all';
	}

	// "/" moves to the search, as on most sites with one; not while typing elsewhere.
	function onKeydown(event: KeyboardEvent) {
		if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) return;
		const target = event.target as HTMLElement | null;
		if (target?.closest('input, textarea, select, [contenteditable="true"], [role="dialog"]')) {
			return;
		}
		if (!searchInput) return;
		event.preventDefault();
		searchInput.focus();
	}

	// --- New project (shallow-routed, so Back closes it) --------------------------

	let pushedNew = false;
	const newOpen = $derived(page.state.newProject === true);
	let start = $state<'own' | 'example'>('own');

	function openNew(choice: 'own' | 'example' = 'own') {
		start = choice;
		pushedNew = true;
		pushState('', { newProject: true });
	}

	function setNewOpen(open: boolean) {
		if (open || !newOpen) return;
		if (pushedNew) {
			pushedNew = false;
			history.back();
		} else {
			replaceState('', {});
		}
	}

	// --- The example ------------------------------------------------------------

	// One key per template, minted on first use and reused while this page lives, so
	// a retry after a failed or timed-out request lands on the same copy rather than
	// a second. Success navigates away, so a later deliberate copy gets a fresh key.
	const keys: Record<string, string> = {};
	let creatingExample = $state(false);

	async function useExample() {
		if (!example || creatingExample) return;
		keys[example.id] ??= crypto.randomUUID();
		creatingExample = true;
		try {
			await onInstantiateTemplate({
				templateId: example.id,
				templateVersion: example.version,
				templateHash: example.config_hash,
				projectName: example.name,
				idempotencyKey: keys[example.id]
			});
		} catch {
			// Reported by the page as `error`; caught only so it is not unhandled.
		} finally {
			creatingExample = false;
		}
	}

	// --- Rename, duplicate, delete --------------------------------------------------

	let renameTarget = $state<ProjectCardData | null>(null);
	let renameName = $state('');
	let renameError = $state<string | null>(null);
	let renaming = $state(false);

	function askRename(card: ProjectCardData) {
		renameTarget = card;
		renameName = card.name;
		renameError = null;
	}

	async function submitRename(event: SubmitEvent) {
		event.preventDefault();
		const target = renameTarget;
		const name = renameName.trim();
		if (!target) return;
		if (!name) {
			renameError = m.create_name_required();
			return;
		}
		renaming = true;
		try {
			await renameProject(target.project_id, name, queryClient);
			renameTarget = null;
		} catch (e) {
			renameError = problemMessage(e, m.project_rename_failed());
		} finally {
			renaming = false;
		}
	}

	async function duplicate(card: ProjectCardData) {
		try {
			const copyId = await duplicateProject(
				card.project_id,
				m.project_duplicate_name({ name: card.name }),
				queryClient
			);
			toast.success(m.project_duplicated({ name: card.name }), {
				action: { label: m.project_card_open(), onClick: () => goto(projectPath(copyId)) }
			});
		} catch (e) {
			toast.error(problemMessage(e, m.project_duplicate_failed({ name: card.name })));
		}
	}

	let deleteTarget = $state<ProjectCardData | null>(null);
	let deleteOpen = $state(false);
	$effect(() => {
		if (!deleteOpen) deleteTarget = null;
	});

	// --- The page's own error (a failed create or copy) ---------------------------

	let dismissed = $state<string | null>(null);
	const visibleError = $derived(error && error !== dismissed ? error : null);
</script>

<svelte:window onkeydown={onKeydown} />

<div class="mx-auto flex max-w-[77.5rem] flex-col gap-5 px-6 pt-8 pb-16">
	<div class="flex flex-wrap items-center justify-between gap-3">
		<div class="flex items-baseline gap-2.5">
			<h1 class="text-2xl font-semibold tracking-tight">{m.projects_title()}</h1>
			{#if cards.length > 0}
				<span class="text-muted-foreground text-sm tabular-nums" aria-live="polite">
					{shown.length === cards.length
						? cards.length
						: m.projects_count_filtered({ shown: shown.length, total: cards.length })}
				</span>
			{/if}
		</div>
		{#if cards.length > 0}
			<Button onclick={() => openNew()}>
				<Plus aria-hidden="true" />
				{m.projects_new()}
			</Button>
		{/if}
	</div>

	{#if visibleError}
		<InlineMessage
			variant="error"
			title={visibleError}
			onDismiss={() => (dismissed = visibleError)}
		/>
	{/if}

	{#if loading}
		<p class="sr-only" role="status">{m.projects_loading()}</p>
		<ul
			class="grid grid-cols-[repeat(auto-fill,minmax(min(100%,16rem),1fr))] gap-4"
			aria-hidden="true"
		>
			{#each { length: 6 }, i (i)}
				<li class="overflow-hidden rounded-2xl border">
					<Skeleton class="aspect-[16/10] rounded-none" />
					<div class="space-y-2 p-3.5">
						<Skeleton class="h-4 w-2/3" />
						<Skeleton class="h-3 w-1/2" />
						<Skeleton class="h-3 w-1/3" />
					</div>
				</li>
			{/each}
		</ul>
	{:else if cardsFailure.current}
		<InlineMessage
			variant="error"
			title={m.projects_load_failed_title()}
			description={m.projects_load_failed_detail()}
			actionLabel={m.projects_retry()}
			actionDisabled={cardsQuery.isFetching}
			onAction={() => void cardsQuery.refetch()}
		/>
	{:else if cards.length === 0}
		<section aria-labelledby="first-project" class="mx-auto mt-4 w-full max-w-[57.5rem] space-y-5">
			<div class="space-y-1">
				<h2 id="first-project" class="text-xl font-semibold tracking-tight">
					{m.projects_first_title()}
				</h2>
				<p class="text-muted-foreground text-sm">{m.projects_first_lede()}</p>
			</div>
			<div class="flex flex-wrap items-stretch gap-4">
				<div class="min-w-0 flex-[3_1_26rem]">
					<ProjectCreateForm chrome="card" {countries} {onCreateProject} />
				</div>
				{#if example}
					<div class="flex min-w-0 flex-[2_1_18rem]">
						<ExampleCard
							variant="card"
							template={example}
							countryName={countryName(example.country_code)}
							owned={ownedExample}
							creating={creatingExample}
							deleting={deletingTemplateIds.includes(example.id)}
							oncreate={useExample}
						/>
					</div>
				{/if}
			</div>
		</section>
	{:else}
		{#if example && !onboardingStore.exampleHidden}
			<ExampleCard
				variant="row"
				template={example}
				countryName={countryName(example.country_code)}
				owned={ownedExample}
				creating={creatingExample}
				deleting={deletingTemplateIds.includes(example.id)}
				oncreate={useExample}
				onhide={() => (onboardingStore.exampleHidden = true)}
			/>
		{/if}

		<div class="flex flex-wrap items-center justify-between gap-2">
			<Segmented
				value={filter}
				onValueChange={(value) => (filter = value)}
				options={filters}
				label={m.projects_filter_label()}
			/>
			<div class="relative w-full sm:w-76">
				<Search
					class="text-muted-foreground pointer-events-none absolute top-2 left-2.5 size-4"
					aria-hidden="true"
				/>
				<Input
					bind:ref={searchInput}
					type="search"
					bind:value={query}
					placeholder={m.projects_search_placeholder()}
					aria-label={m.projects_search_label()}
					class="pl-8"
				/>
			</div>
		</div>

		{#if shown.length === 0}
			<div class="flex flex-col items-center gap-3 px-4 py-14 text-center">
				<p class="text-sm font-medium">{noMatchText}</p>
				<Button variant="outline" onclick={clearFilters}>{m.projects_clear_filters()}</Button>
			</div>
		{:else}
			<ul class="grid grid-cols-[repeat(auto-fill,minmax(min(100%,16rem),1fr))] gap-4">
				{#each shown as card (card.project_id)}
					<ProjectCard
						{card}
						countryName={countryName(card.country_code)}
						onrename={askRename}
						onduplicate={duplicate}
						ondelete={(target) => {
							deleteTarget = target;
							deleteOpen = true;
						}}
					/>
				{/each}
			</ul>
		{/if}
	{/if}
</div>

<Dialog.Root open={newOpen} onOpenChange={setNewOpen}>
	<Dialog.Content>
		<Dialog.Title>{m.new_project_title()}</Dialog.Title>
		<Dialog.Description>{m.new_project_description()}</Dialog.Description>
		{#if example}
			<p id="new-project-start" class="sr-only">{m.new_project_start()}</p>
			<ChoiceGroup
				value={start}
				onValueChange={(value) => (start = value)}
				labelledby="new-project-start"
				choices={[
					{ value: 'own', label: m.create_own_title(), description: m.new_project_own_detail() },
					{
						value: 'example',
						label: m.new_project_example(),
						description: m.new_project_example_detail({ name: example.name })
					}
				]}
			/>
		{/if}
		{#if start === 'example' && example}
			<ExampleCard
				variant="summary"
				template={example}
				countryName={countryName(example.country_code)}
				owned={ownedExample}
				creating={creatingExample}
				deleting={deletingTemplateIds.includes(example.id)}
				oncreate={useExample}
			/>
		{:else}
			<ProjectCreateForm chrome="plain" {countries} {onCreateProject} />
		{/if}
	</Dialog.Content>
</Dialog.Root>

<Dialog.Root
	open={renameTarget !== null}
	onOpenChange={(open) => {
		if (!open) renameTarget = null;
	}}
>
	<Dialog.Content class="max-w-md">
		<Dialog.Title>{m.project_rename_title()}</Dialog.Title>
		<form class="space-y-5" onsubmit={submitRename} novalidate>
			<div class="space-y-2">
				<Label for="rename-project">{m.create_name_label()}</Label>
				<Input
					id="rename-project"
					autocomplete="off"
					bind:value={renameName}
					aria-invalid={renameError ? true : undefined}
					aria-describedby={renameError ? 'rename-project-error' : undefined}
				/>
				{#if renameError}
					<p id="rename-project-error" class="text-destructive text-xs">{renameError}</p>
				{/if}
			</div>
			<div class="flex justify-end gap-2">
				<Button type="button" variant="outline" onclick={() => (renameTarget = null)}>
					{m.confirm_cancel()}
				</Button>
				<Button type="submit" disabled={renaming} aria-busy={renaming}>
					{m.project_rename_submit()}
				</Button>
			</div>
		</form>
	</Dialog.Content>
</Dialog.Root>

<ConfirmDialog
	bind:open={deleteOpen}
	title={m.project_delete_title({ name: deleteTarget?.name ?? '' })}
	description={m.project_delete_description()}
	onconfirm={async () => {
		if (deleteTarget) await onDeleteProject(deleteTarget.project_id, deleteTarget.name);
	}}
/>
