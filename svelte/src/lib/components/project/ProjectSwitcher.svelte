<script lang="ts">
	import { Trash2 } from '@lucide/svelte';
	import { Button } from '$lib/components/ui/button';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { LoadingState } from '$lib/components/ui/loading-state';
	import { LAS_PALMAS_CODENAME } from '$lib/stores/project.svelte';

	export type ProjectRow = {
		project_id: string;
		codename: string;
		name: string;
		created_at: string;
	};

	type Identity = { id: string; name: string; codename: string };

	let {
		currentId = '',
		projects = [],
		status = 'ok',
		onOpenProject,
		onOpenExample,
		onDeleteProject
	}: {
		currentId?: string;
		projects?: ProjectRow[];
		status?: 'loading' | 'error' | 'ok';
		onOpenProject: (id: string, identity: { name: string; codename: string }) => void;
		onOpenExample: (existing?: Identity) => void | Promise<void>;
		onDeleteProject: (id: string, name: string) => void | Promise<void>;
	} = $props();

	let deleteTarget = $state<{ id: string; name: string } | null>(null);
	let confirmOpen = $state(false);
	let examplePending = $state(false);

	const exampleProject = $derived(projects.find((p) => p.codename === LAS_PALMAS_CODENAME));

	$effect(() => {
		if (!confirmOpen && deleteTarget !== null) deleteTarget = null;
	});

	const fmtDate = (iso: string) =>
		new Date(iso).toLocaleDateString(undefined, {
			year: 'numeric',
			month: 'short',
			day: 'numeric'
		});

	async function openExample() {
		if (examplePending) return;
		examplePending = true;
		try {
			await onOpenExample(
				exampleProject
					? {
							id: exampleProject.project_id,
							name: exampleProject.name,
							codename: exampleProject.codename
						}
					: undefined
			);
		} finally {
			examplePending = false;
		}
	}
</script>

<section class="bg-card text-card-foreground space-y-4 rounded-2xl border p-6 shadow-sm">
	<div class="flex items-start justify-between gap-4">
		<div>
			<h2 class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">Projects</h2>
			<p class="text-muted-foreground mt-1 text-sm">
				Open an existing project or remove one you no longer need.
			</p>
		</div>
		{#if !exampleProject}
			<Button
				variant="outline"
				onclick={openExample}
				disabled={examplePending}
				aria-busy={examplePending}
			>
				{examplePending ? 'Opening…' : 'Open example'}
			</Button>
		{/if}
	</div>

	{#if status === 'loading'}
		<LoadingState size="inline" message="Loading…" />
	{:else if status === 'error'}
		<p class="text-destructive text-sm">Could not reach the API. Is the backend running?</p>
	{:else if projects.length === 0}
		<div class="rounded-xl border border-dashed p-5">
			<p class="font-medium">No projects yet</p>
			<p class="text-muted-foreground mt-1 text-sm">
				Create a project to start configuring a study area.
			</p>
		</div>
	{:else}
		<ul class="divide-border divide-y">
			{#each projects as p (p.project_id)}
				<li class="flex items-center justify-between gap-4 py-3">
					<div class="min-w-0">
						<p class="truncate font-medium">
							{p.name}
							{#if p.project_id === currentId}
								<span
									class="ml-2 rounded-full bg-emerald-500/10 px-2 py-0.5 text-xs font-semibold text-emerald-400"
									>current</span
								>
							{/if}
							{#if p.codename === LAS_PALMAS_CODENAME}
								<span
									class="bg-muted text-muted-foreground ml-2 rounded-full px-2 py-0.5 text-xs font-semibold"
									>built-in</span
								>
							{/if}
						</p>
						<p class="text-muted-foreground truncate text-xs">{fmtDate(p.created_at)}</p>
					</div>
					<div class="flex shrink-0 items-center gap-1">
						<Button
							variant="outline"
							onclick={() => onOpenProject(p.project_id, { name: p.name, codename: p.codename })}
						>
							Open
						</Button>
						{#if p.codename !== LAS_PALMAS_CODENAME}
							<Button
								variant="ghost"
								size="icon-sm"
								class="text-muted-foreground hover:text-destructive"
								aria-label={`Delete ${p.name}`}
								title="Delete project"
								onclick={() => {
									deleteTarget = { id: p.project_id, name: p.name };
									confirmOpen = true;
								}}
							>
								<Trash2 class="size-4" />
							</Button>
						{/if}
					</div>
				</li>
			{/each}
		</ul>
	{/if}
</section>

<ConfirmDialog
	bind:open={confirmOpen}
	title={`Delete “${deleteTarget?.name ?? ''}”?`}
	description="This permanently removes the project and all its data. This cannot be undone."
	confirmLabel="Delete"
	onconfirm={async () => {
		if (deleteTarget) await onDeleteProject(deleteTarget.id, deleteTarget.name);
		confirmOpen = false;
	}}
/>
