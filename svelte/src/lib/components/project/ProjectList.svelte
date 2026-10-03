<script lang="ts">
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { formatDate } from '#lib/utils.js';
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

<!-- Rows are hover targets, so the list is padding + gaps rather than a `divide-y`.
	 A divider on the row itself draws its hairline exactly where the hover band's
	 edge lands, so the band always looks clipped by a stray line. The separator
	 below is drawn in the GAP between two bands instead (see the style block), so
	 it reads continuously and no band can ever cut it.
	 Geometry follows the app's dropdown menus — a `p-2` frame with rounded items
	 nested inside. The item radius is the card's minus the frame padding
	 (16px − 8px = 8px = `rounded-md`), which keeps the corners concentric instead
	 of a band corner cutting across the card's own curve. -->
<div class="bg-card text-card-foreground rounded-2xl border p-2 shadow-sm">
	<ul class="space-y-2">
		{#each projects as p (p.project_id)}
			<li
				class="hover:bg-accent relative flex items-center justify-between gap-4 rounded-md px-4 py-2 transition-colors"
			>
				<div class="min-w-0">
					<p class="truncate font-medium">
						{p.name}
						{#if p.project_id === currentId}
							<span
								class="bg-ok/10 text-ok-foreground ml-2 rounded-full px-2 py-0.5 text-xs font-semibold"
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

<style>
	/* Separator drawn in the gap ABOVE each row but the first, not on the row
	   itself. Keeping it out of the row means the hover band — which is rounded and
	   opaque — can never clip it or sit half on top of it, which is exactly what a
	   `divide-y` does to a rounded hover. Inset to the row's own horizontal padding
	   so it lines up with the text rather than running wall to wall.
	   Centred in the 8px gap (`space-y-2`), so there is 4px of clear air between the
	   line and the hover band on either side of it — at 4px the band crowded the
	   line and the pair read as one thick smudge. */
	li + li::before {
		content: '';
		position: absolute;
		inset-inline: 1rem;
		top: -0.25rem;
		height: 1px;
		background: var(--border);
	}
</style>
