<script lang="ts">
	import { goto } from '$app/navigation';
	import { listProjects } from '$lib/services/projects';
	import { appState } from '$lib/state/app';
	import type { components } from '$lib/types/api';
	import { Button, ClickableTile, InlineLoading, Modal, Tag } from 'carbon-components-svelte';
	import TrashCan from 'carbon-icons-svelte/lib/TrashCan.svelte';

	type ProjectSummary = components['schemas']['ProjectSummary'];

	interface Props {
		onopen?: (name: string) => Promise<void>;
	}

	let { onopen }: Props = $props();

	let projects = $state<ProjectSummary[]>([]);
	let loading = $state(true);
	let error = $state<string | null>(null);
	let currentProject = $state<string | null>(null);
	let deletingProject = $state<string | null>(null);
	let deleteModalOpen = $state(false);
	let projectToDelete = $state<string | null>(null);

	async function loadProjects(): Promise<void> {
		loading = true;
		error = null;

		try {
			const { data, error: err } = await listProjects();

			if (err) {
				error = err;
				projects = [];
			} else {
				projects = data ?? [];
			}
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to load projects';
			projects = [];
		} finally {
			loading = false;
		}
	}

	async function handleProjectClick(name: string): Promise<void> {
		if (name === currentProject || deletingProject) return;

		error = null;

		try {
			await appState.select(name);

			if (onopen) {
				await onopen(name);
			} else {
				await goto('/results');
			}
		} catch (err) {
			console.error('Failed to open project:', err);
			error = err instanceof Error ? err.message : 'Failed to open project';
		}
	}

	async function handleDelete(name: string, event: MouseEvent): Promise<void> {
		event.stopPropagation();

		if (name === 'example' || name === currentProject || deletingProject) return;

		// Show confirmation modal instead of immediate deletion
		projectToDelete = name;
		deleteModalOpen = true;
	}

	// New function to handle confirmed deletion
	async function confirmDelete(): Promise<void> {
		if (!projectToDelete) return;

		const name = projectToDelete;
		deleteModalOpen = false;
		projectToDelete = null;

		error = null;
		deletingProject = name;

		try {
			await appState.remove(name);
			// Update local list instead of reloading everything
			projects = projects.filter((project) => project.name !== name);
		} catch (err) {
			console.error('Failed to delete project:', err);
			error = err instanceof Error ? err.message : 'Failed to delete project';
		} finally {
			deletingProject = null;
		}
	}

	function cancelDelete(): void {
		deleteModalOpen = false;
		// projectToDelete = null;
	}

	// Keep track of current project
	$effect(() => {
		const unsubscribe = appState.subscribe((state) => {
			currentProject = state.activeProject;
		});
		return unsubscribe;
	});

	// Load projects on mount
	$effect(() => {
		void loadProjects();
	});
</script>

{#if loading}
	<InlineLoading />
{:else if error}
	<p><strong>Error:</strong> {error}</p>
{:else if projects.length === 0}
	<p>No projects found.</p>
{:else}
	<div class="project-grid">
		{#each projects as project (project.name)}
			{@const isCurrent = currentProject === project.name}
			{@const isDeleting = deletingProject === project.name}
			{@const isExample = project.name === 'example'}

			<ClickableTile
				disabled={isCurrent || isDeleting}
				onclick={() => handleProjectClick(project.name)}
			>
				<div class="project-header">
					<div class="project-title">
						<strong>{project.name}</strong>

						{#if isExample}
							<Tag type="blue">Example</Tag>
						{/if}

						{#if isCurrent}
							<Tag type="gray">Current</Tag>
						{/if}

						{#if isDeleting}
							<InlineLoading description="Deleting..." status="active" />
						{/if}
					</div>

					{#if !isExample}
						<Button
							kind="ghost"
							size="small"
							iconDescription="Delete project"
							onclick={(e) => handleDelete(project.name, e)}
							disabled={isCurrent || !!deletingProject}
							hasIconOnly
						>
							<TrashCan slot="icon" />
						</Button>
					{/if}
				</div>

				<div class="project-description">
					{isExample
						? 'Try out the app with sample data'
						: 'Click to open project'}
				</div>
			</ClickableTile>
		{/each}
	</div>
    <!-- Delete confirmation modal -->

    <Modal
    bind:open={deleteModalOpen}
    modalHeading="Delete Project"
    primaryButtonText="Delete"
    secondaryButtonText="Cancel"
    primaryButtonDisabled={deletingProject !== null}
    on:click:button--primary={confirmDelete}
    on:click:button--secondary={cancelDelete}
    size="sm"
    >
    <p>Are you sure you want to delete project <strong>{projectToDelete}</strong>? This action cannot be undone.</p>
    </Modal>
{/if}

<style>
	.project-grid {
		display: grid;
		grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
		gap: 1rem;
		width: 100%;
	}

	.project-grid :global(.cds--tile) {
		height: 100%;
	}

	.project-header {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 0.5rem;
	}

	.project-title {
		display: flex;
		align-items: center;
		gap: 0.5rem;
		flex-wrap: wrap;
	}

	.project-description {
		margin-top: 0.25rem;
		color: var(--cds-text-secondary);
		font-size: 0.875rem;
	}
</style>
