<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import { api } from '#lib/api/client.js';
	import { problemMessage } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';

	// What one account owns, and the one thing that can be done about it without
	// destroying anything: hand a project to somebody else.
	//
	// This is the panel an administrator reads BEFORE deciding to delete. "Close
	// this account" and "close this account and its four projects" are different
	// decisions, and the user table alone cannot tell them apart.
	//
	// It says that by SHOWING the projects, not by narrating them. A line of
	// prose above the list restated the count from the heading and warned about a
	// deletion nobody had started — and the confirm dialog already spells out
	// what deletion destroys, in the one place where it is about to happen.
	//
	// Empty renders NOTHING for the same reason: the heading above already reads
	// "Projects (0)", so a line saying "None." was the count a second time.

	type Candidate = { id: string; email: string };
	type Project = { id: string; codename: string; name: string };

	// Transfer targets are loaded on first use, never up front: this renders on the
	// account page, which knows one user and would otherwise have to fetch the whole
	// console to fill a dropdown nobody may open.
	let { userId }: { userId: string } = $props();

	let fetchedCandidates = $state<Candidate[] | null>(null);
	const transferTargets = $derived(fetchedCandidates ?? []);
	// The empty row is the resting state — a transfer only arms once a
	// destination is picked, and the Transfer button stays disabled until then.
	const transferOptions = $derived([
		{ value: '', label: 'Transfer to…' },
		...transferTargets.map((candidate) => ({ value: candidate.id, label: candidate.email }))
	]);

	async function loadCandidates() {
		if (fetchedCandidates !== null) return;
		const { data } = await api.GET('/api/v1/admin/users', {});
		const items = ((data as { items?: Candidate[] } | undefined)?.items ?? []) as (Candidate & {
			status: string;
		})[];
		fetchedCandidates = items.filter((u) => u.id !== userId && u.status === 'active');
	}

	let projects = $state<Project[]>([]);
	let loading = $state(true);
	let error = $state<string | null>(null);
	let busy = $state<string | null>(null);
	//: Destination per project row, so two transfers in a row do not inherit
	//: each other's target.
	let destination = $state<Record<string, string>>({});

	async function load() {
		loading = true;
		const { data, error: err } = await api.GET('/api/v1/admin/users/{user_id}/projects', {
			params: { path: { user_id: userId } }
		});
		loading = false;
		if (err) {
			error = problemMessage(err, 'Could not load that account’s projects.');
			return;
		}
		projects = (data ?? []) as Project[];
	}

	$effect(() => {
		void load();
	});

	async function transfer(project: Project) {
		const to = destination[project.id];
		if (!to) return;
		error = null;
		busy = project.id;
		// Transfer needs recent MFA (§4.9) — it moves a project between accounts.
		// The retry is safe precisely because the key is stable: a re-run after
		// the prompt resumes the same operation rather than starting a second.
		const { error: err } = await withRecentMfa(() =>
			api.POST('/api/v1/admin/projects/{project_id}/transfer', {
				params: {
					path: { project_id: project.id },
					// The key is ours to choose and must be STABLE for this pair: a retry
					// after a timeout has to resume the same operation, not start a second
					// one copying the same files again. It rides the Idempotency-Key
					// header — the API's one idempotency convention.
					header: { 'Idempotency-Key': `admin-transfer:${project.id}:${to}` }
				},
				body: { dst_owner_id: to }
			})
		);
		busy = null;
		if (err) {
			// 409 `destination_codename_conflict` when the destination already owns a
			// project of that codename — codenames are immutable after creation, so
			// the server refuses rather than silently renaming an activated project.
			error = problemMessage(err, `Could not transfer “${project.name}”.`);
			return;
		}
		toast.success(`“${project.name}” transferred.`);
		await load();
	}

	// A transfer moves a project between accounts and the recipient is never asked,
	// so it gets the same courtesy the delete below it gets: say what is about to
	// happen, and to whom, before it happens. `destructive={false}` — nothing is
	// destroyed, and dressing it in red would spend the colour that marks the one
	// action on this page which really is irreversible.
	let confirming = $state<Project | null>(null);
	let confirmOpen = $state(false);
	const emailOf = (id: string) => transferTargets.find((c) => c.id === id)?.email ?? 'that account';

	function askTransfer(project: Project) {
		if (!destination[project.id]) return;
		confirming = project;
		confirmOpen = true;
	}
</script>

<div class="space-y-2">
	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	{#if loading}
		<p class="text-muted-foreground text-sm">Loading projects…</p>
	{:else if projects.length > 0}
		<!-- Same shell as the picker's `ProjectList`: a `p-2` frame with rounded
			 items nested inside, the item radius being the card's minus the frame
			 padding so the corners stay concentric. Rows here are NOT hover targets —
			 only the Select and the Transfer button do anything — so the hover band is
			 deliberately left off rather than implying a clickable row. -->
		<div class="bg-card text-card-foreground rounded-2xl border p-2 shadow-sm">
			<ul class="space-y-2">
				{#each projects as project (project.id)}
					<li
						class="relative flex flex-wrap items-center justify-between gap-2 rounded-md px-4 py-2"
					>
						<div class="min-w-0">
							<p class="truncate text-sm font-medium">{project.name}</p>
							<p class="text-muted-foreground truncate font-mono text-xs">{project.codename}</p>
						</div>
						<div class="flex shrink-0 items-center gap-2">
							<label class="sr-only" for={`dst-${project.id}`}>Transfer to</label>
							<Select
								id={`dst-${project.id}`}
								bind:value={destination[project.id]}
								class="w-56"
								options={transferOptions}
								onfocus={loadCandidates}
								onpointerdown={loadCandidates}
							/>
							<Button
								variant="outline"
								size="sm"
								disabled={busy !== null || !destination[project.id]}
								onclick={() => askTransfer(project)}
							>
								{busy === project.id ? 'Transferring…' : 'Transfer'}
							</Button>
						</div>
					</li>
				{/each}
			</ul>
		</div>
	{/if}
</div>

<ConfirmDialog
	bind:open={confirmOpen}
	title="Transfer ownership?"
	description={confirming
		? `“${confirming.name}” moves to ${emailOf(destination[confirming.id])}, together with the uploads it references. Transferring back is possible; a project with a running workflow is refused.`
		: ''}
	confirmLabel="Transfer"
	destructive={false}
	onconfirm={async () => {
		confirmOpen = false;
		if (confirming) await transfer(confirming);
	}}
/>

<style>
	/* Mirrors `ProjectList`'s separator, and for the same reason: the rule is drawn
	   in the GAP above each row but the first, not on the row itself, so it lines
	   up with the text and cannot be clipped by a row's own rounded corners the way
	   a `divide-y` hairline is. Duplicated rather than shared — Svelte scopes
	   styles to the component that owns the markup, so a snippet-based extraction
	   would need `:global`, and the two lists take different actions and different
	   secondary text anyway. Keep the two in step by eye; it is six lines. */
	li + li::before {
		content: '';
		position: absolute;
		inset-inline: 1rem;
		top: -0.25rem;
		height: 1px;
		background: var(--border);
	}
</style>
