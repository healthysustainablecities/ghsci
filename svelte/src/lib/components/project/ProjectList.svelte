<script lang="ts">
	import { Button } from '$lib/components/ui/button';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { formatDate } from '$lib/utils';
	import { Trash2 } from '@lucide/svelte';

	// Renders a NON-EMPTY list, and only that. The selector owns the loading, error
	// and first-run states — it has to, because they replace the whole screen
	// (catalog and create form included), not just this card. Carrying a `status`
	// prop and an empty state here meant three branches no caller could reach.

	export type ProjectRow = {
		project_id: string;
		codename: string;
		name: string;
		created_at: string;
		/** Set when the project was instantiated from a template. The selector uses
		 *  it to point that template's card at this project. */
		origin_template_id?: string | null;
	};

	let {
		currentId = '',
		projects = [],
		onOpenProject,
		onDeleteProject
	}: {
		currentId?: string;
		projects?: ProjectRow[];
		onOpenProject: (id: string, identity: { name: string; codename: string }) => void;
		onDeleteProject: (id: string, name: string) => void | Promise<void>;
	} = $props();

	let deleteTarget = $state<{ id: string; name: string } | null>(null);
	let confirmOpen = $state(false);

	$effect(() => {
		if (!confirmOpen && deleteTarget !== null) deleteTarget = null;
	});
</script>

<!-- `px-6 py-3` rather than `p-6`: each row already carries `py-3`, so a full p-6
	 stacked 24px of card padding on top of the row's own 12px and left the block
	 looking taller than the content in it. -->
<div class="bg-card text-card-foreground rounded-2xl border px-6 py-3 shadow-sm">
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
					</p>
					<p class="text-muted-foreground truncate text-xs">{formatDate(p.created_at)}</p>
				</div>
				<div class="flex shrink-0 items-center gap-2">
					<!-- `sm` is h-7, the same height as the trash's `icon-sm` beside it. -->
					<Button
						variant="outline"
						size="sm"
						onclick={() => onOpenProject(p.project_id, { name: p.name, codename: p.codename })}
					>
						Open
					</Button>
					<div class="size-7">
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
					</div>
				</div>
			</li>
		{/each}
	</ul>
</div>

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
