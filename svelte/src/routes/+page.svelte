<script lang="ts">
	// The root route is the project PICKER, and nothing else.
	//
	// It used to be both picker and dashboard, switching on whether a project
	// happened to be open in the store. With project-scoped URLs the dashboard has
	// an address of its own (`/projects/{id}`), so this route has one job — and the
	// localStorage pointer demotes from "the open project" to a resume hint used
	// only here, which is what lets two tabs hold two different projects.
	import { afterNavigate, goto } from '$app/navigation';
	import { page } from '$app/state';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { awaitProjectDeletion, deleteProjectAndReconcile } from '#lib/api/projectActions.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import { instantiateTemplate, projectsQueryOptions } from '#lib/api/queries.js';
	import { problemOf } from '#lib/api/submit.js';
	import ProjectSelector from '#lib/components/project/ProjectSelector.svelte';
	import { projectPath } from '#lib/nav/paths.js';
	import { readPointer } from '#lib/stores/project/persistence.js';
	import { projectStore, type ProjectCreateInput } from '#lib/stores/project.svelte.js';

	let selectorError = $state<string | null>(null);
	let deleteError = $state<string | null>(null);

	const queryClient = useQueryClient();

	// Resume: with a pointer and no explicit project-management intent, go straight
	// to the project the user last had open. This is the ONLY consumer of the
	// pointer now — every other surface reads the id from the URL.
	let initialIntentHandled = false;

	afterNavigate(({ shallow }) => {
		if (shallow) return;
		if (initialIntentHandled) return;
		initialIntentHandled = true;
		const managing =
			page.url.searchParams.has('projects') ||
			page.url.searchParams.has('new-project') ||
			page.url.searchParams.has('example');
		if (!managing) {
			const pointer = readPointer();
			// Resume only to a project that STILL EXISTS. A pointer outlives its
			// project whenever one is deleted elsewhere, or the database is reset
			// under a browser that kept its localStorage — and resuming blind then
			// navigated into an id the project route recreated from the blank default
			// draft, so a dead pointer reappeared as "Untitled project". Confirm
			// against the list first; a miss drops the pointer and shows the picker,
			// which is what a first run should look like.
			if (pointer) {
				void (async () => {
					try {
						const list = await queryClient.ensureQueryData(projectsQueryOptions());
						if (list.some((p) => p.project_id === pointer)) {
							await goto(projectPath(pointer), { replace: true });
							return;
						}
					} catch {
						// List unreachable — stay on the picker rather than guess.
						return;
					}
					projectStore.close();
				})();
			}
			return;
		}

		// An explicit project-management intent. The picker is ONE screen now —
		// projects, templates and the blank-project form all on it — so every one
		// of these params means the same thing: show it instead of resuming. They
		// survive only as inbound links (top bar, welcome dialog, old bookmarks).
		// Consume the one-shot param so a reload doesn't re-open the picker.
		// Navigation APIs are only valid after the client router has mounted; an
		// eager effect here threw before the projects query could settle and left
		// the page loading.
		goto('/', { shallow: true, replace: true });
	});

	// Each handler navigates into the project ONLY on success; on failure it keeps
	// the picker open with a reason instead of dropping the user on a blank project.
	async function openProject(id: string, identity: { name: string; codename: string }) {
		selectorError = null;
		const res = await projectStore.open(id, identity);
		if (res.ok) await goto(projectPath(id));
		else selectorError = res.message;
	}

	// Create lands on the Overview, exactly as `openProject` does — one destination
	// after opening a project, not two. It used to deep-link into
	// `settings/region?onboarding=1`, which dropped the user mid-hierarchy on a page
	// with no way back and no way on: the checklist, the readiness count and the
	// single next action all live on the Overview, and the create flow skipped them.
	// A new project is 3/4 complete (the form supplies name/country/year, the draft
	// defaults supply the sources), so the Overview names Region as the one gap and
	// links straight to it. The `?onboarding=1` flag was never read by anything.
	async function createProject(input: ProjectCreateInput) {
		selectorError = null;
		const res = await projectStore.create(input);
		if (res.ok) {
			await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
			await goto(projectPath(projectStore.id));
		} else selectorError = res.message;
	}

	// Instantiating a template is a SERVER operation: it creates the project,
	// stamps the owner, and records an idempotency key so a retry after a timeout
	// resolves to the same project instead of a second one. The client no longer
	// finds-or-creates an example row — the server seeds the built-in example and
	// gives each account its own copy, and the client guessing at one is what
	// produced `las-palmas-example_2`.
	//
	// It starts NO workflow. We navigate into the new project, where running it is
	// its own confirmation.
	async function instantiate(input: {
		templateId: string;
		templateVersion: string;
		templateHash: string;
		projectName: string;
		idempotencyKey: string;
	}) {
		selectorError = null;
		try {
			const created = await instantiateTemplate(input);
			await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
			await projectStore.open(created.project_id, {
				name: created.name,
				codename: created.codename
			});
			await goto(projectPath(created.project_id));
		} catch (error) {
			// "You already have one." The catalog normally never lets this be clicked
			// — it labels an owned template "Open your copy" — but its list can be one
			// tab stale, and the server is the only one that knows for sure. The 409
			// carries the id of the copy you already have precisely so this is an OPEN
			// rather than an error the user can do nothing with.
			const problem = problemOf(error);
			const existing = problem?.context?.project_id;
			if (problem?.code === 'template_already_instantiated' && typeof existing === 'string') {
				await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
				const row = (await queryClient.ensureQueryData(projectsQueryOptions())).find(
					(p) => p.project_id === existing
				);
				if (row) {
					await openProject(existing, { name: row.name, codename: row.codename });
					return;
				}
			}
			// Reported inline rather than thrown on: the catalog awaits this to clear
			// its pending state, and the picker is where the user still is.
			selectorError = error instanceof Error ? error.message : String(error);
		}
	}

	// Deleting is 202 + background stages. The project leaves every list inside the
	// request, so nothing here waits on the user's behalf — EXCEPT the template it
	// came from: its mirror row is dropped last, and instantiating again before
	// that lands is refused. So the template id stays "busy" until the operation
	// finishes, and the picker disables that card meanwhile.
	let deletingTemplateIds = $state<string[]>([]);

	async function deleteProject(id: string, name: string) {
		deleteError = null;
		// Read BEFORE the delete: `deleteProjectAndReconcile` invalidates this cache,
		// and the row carrying `origin_template_id` is the one about to vanish.
		// `getQueryData` is synchronous — awaiting it would only look asynchronous.
		const templateId =
			queryClient
				.getQueryData<{ project_id: string; origin_template_id?: string | null }[]>(
					queryKeys.projects()
				)
				?.find((p) => p.project_id === id)?.origin_template_id ?? null;
		try {
			const operationId = await deleteProjectAndReconcile(id, name, queryClient);
			if (!templateId) return;
			deletingTemplateIds = [...deletingTemplateIds, templateId];
			try {
				await awaitProjectDeletion(operationId);
			} finally {
				deletingTemplateIds = deletingTemplateIds.filter((t) => t !== templateId);
				// The card re-reads `owned` from the project list, which the delete
				// already invalidated — but the deletion finished after that, so
				// refresh once more or the template stays "yours" until something else
				// refetches.
				await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
			}
		} catch (e) {
			deleteError = e instanceof Error ? e.message : String(e);
		}
	}
</script>

<svelte:head><title>GHSCI</title></svelte:head>

<ProjectSelector
	currentId={projectStore.id}
	{deletingTemplateIds}
	error={selectorError}
	onOpenProject={openProject}
	onCreateProject={createProject}
	onInstantiateTemplate={instantiate}
	onDeleteProject={deleteProject}
/>

{#if deleteError}
	<div
		class="border-destructive/40 bg-destructive/10 text-destructive fixed bottom-6 left-1/2 z-50 flex max-w-md -translate-x-1/2 items-start gap-3 rounded-xl border px-4 py-3 text-sm shadow-lg"
		role="alert"
	>
		<span class="flex-1">{deleteError}</span>
		<button
			class="text-destructive/70 hover:text-destructive font-medium"
			onclick={() => (deleteError = null)}>Dismiss</button
		>
	</div>
{/if}
