<script lang="ts">
	// The root route is the project PICKER, and nothing else.
	//
	// It used to be both picker and dashboard, switching on whether a project
	// happened to be open in the store. With project-scoped URLs the dashboard has
	// an address of its own (`/projects/{id}`), so this route has one job — and the
	// localStorage pointer demotes from "the open project" to a resume hint used
	// only here, which is what lets two tabs hold two different projects.
	import { goto, replaceState } from '$app/navigation';
	import { page } from '$app/state';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { deleteProjectAndReconcile } from '$lib/api/projectActions';
	import { queryKeys } from '$lib/api/queryKeys';
	import { catalogEnumsQuery, fetchProjects } from '$lib/api/queries';
	import ProjectSelector from '$lib/components/project/ProjectSelector.svelte';
	import { projectPath } from '$lib/nav/paths';
	import { readPointer } from '$lib/stores/project/persistence';
	import {
		LAS_PALMAS_CODENAME,
		projectStore,
		type ProjectCreateInput
	} from '$lib/stores/project.svelte';
	import { topbar } from '$lib/stores/topbar.svelte';

	let selectorError = $state<string | null>(null);
	let deleteError = $state<string | null>(null);
	let projectSelectorMode = $state<'switch' | 'create'>('switch');

	// Warm the catalog-enums cache so the config forms load instantly later.
	catalogEnumsQuery();

	$effect(() => {
		topbar.clear();
	});

	const queryClient = useQueryClient();

	// Resume: with a pointer and no explicit project-management intent, go straight
	// to the project the user last had open. This is the ONLY consumer of the
	// pointer now — every other surface reads the id from the URL.
	$effect(() => {
		const managing =
			page.url.searchParams.has('projects') ||
			page.url.searchParams.has('new-project') ||
			page.url.searchParams.has('example');
		if (managing) return;
		const pointer = readPointer();
		if (pointer) goto(projectPath(pointer), { replaceState: true });
	});

	// The top bar lands here with an explicit project-management intent. Consume the
	// one-shot param so a reload doesn't re-open the picker.
	$effect(() => {
		if (page.url.searchParams.has('new-project')) {
			projectSelectorMode = 'create';
			replaceState('/', {});
		} else if (page.url.searchParams.has('projects')) {
			projectSelectorMode = 'switch';
			replaceState('/', {});
		} else if (page.url.searchParams.has('example')) {
			// The welcome dialog lands here to open the example directly (an action,
			// not a view). Consume the one-shot before opening so a reload can't
			// re-trigger it.
			replaceState('/', {});
			void openExample();
		}
	});

	// Each handler navigates into the project ONLY on success; on failure it keeps
	// the picker open with a reason instead of dropping the user on a blank project.
	async function openProject(id: string, identity: { name: string; codename: string }) {
		selectorError = null;
		const res = await projectStore.open(id, identity);
		if (res.ok) await goto(projectPath(id));
		else selectorError = res.message;
	}

	async function createProject(input: ProjectCreateInput) {
		selectorError = null;
		const res = await projectStore.create(input);
		if (res.ok) {
			await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
			await goto(`${projectPath(projectStore.id, 'settings/region')}?onboarding=1`);
		} else selectorError = res.message;
	}

	// The single "open the example" operation every entry point funnels to. Load the
	// projects list FIRST (ensureQueryData → cached-or-fetch) so we resolve the
	// server-seeded row instead of minting a duplicate — codename is UNIQUE, so a
	// fresh uuid would become `las-palmas-example_2`. A miss (dev with seeding off)
	// correctly mints it.
	async function openExample() {
		selectorError = null;
		const list = await queryClient.ensureQueryData({
			queryKey: queryKeys.projects(),
			queryFn: fetchProjects
		});
		const row = list.find((p) => p.codename === LAS_PALMAS_CODENAME);
		const existing = row
			? { id: row.project_id, name: row.name, codename: row.codename }
			: undefined;
		const res = await projectStore.ensureExampleProject(existing);
		if (res.ok) {
			await queryClient.invalidateQueries({ queryKey: queryKeys.projects() });
			await goto(projectPath(projectStore.id));
		} else selectorError = res.message;
	}

	async function deleteProject(id: string, name: string) {
		deleteError = null;
		try {
			await deleteProjectAndReconcile(id, name, queryClient);
		} catch (e) {
			deleteError = e instanceof Error ? e.message : String(e);
		}
	}
</script>

<svelte:head><title>GHSCI</title></svelte:head>

<ProjectSelector
	currentId={projectStore.id}
	initialMode={projectSelectorMode}
	error={selectorError}
	onOpenProject={openProject}
	onCreateProject={createProject}
	onOpenExample={openExample}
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
