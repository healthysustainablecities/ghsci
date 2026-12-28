<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { withRecentMfa } from '#lib/admin/recentMfa.svelte.js';
	import type { UserRow } from '#lib/admin/usersTable.js';
	import { api } from '#lib/api/client.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage, settled } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { QueryState } from '#lib/components/ui/query-state/index.js';
	import * as m from '#lib/paraglide/messages.js';

	// What one account owns, and the one thing that can be done about it without
	// destroying anything: hand a project to somebody else.
	//
	// This is the panel an administrator reads BEFORE deciding to delete. "Close
	// this account" and "close this account and its four projects" are different
	// decisions, and the user table alone cannot tell them apart.
	//
	// Empty renders NOTHING: the heading above already reads "Projects (0)".

	type Project = components['schemas']['OwnedProject'];

	// Transfer targets are loaded on first use, never up front: this renders on the
	// account page, which knows one user and would otherwise have to fetch the whole
	// console to fill a dropdown nobody may open.
	let { userId, ontransferred }: { userId: string; ontransferred?: () => void } = $props();

	let candidates = $state.raw<UserRow[] | null>(null);
	let candidatesFailed = $state(false);
	let askingCandidates = false;
	// The empty row is the resting state — a transfer only arms once a
	// destination is picked, and the Transfer button stays disabled until then.
	const transferOptions = $derived([
		{ value: '', label: m.admin_transfer_choose() },
		...(candidates ?? []).map((candidate) => ({ value: candidate.id, label: candidate.email }))
	]);

	async function loadCandidates() {
		// Opening the list fires both a press and a focus.
		if (candidates || askingCandidates) return;
		askingCandidates = true;
		const { data } = await settled(api.GET('/api/v1/admin/users', {}));
		askingCandidates = false;
		candidatesFailed = !data;
		if (data) candidates = data.items.filter((u) => u.id !== userId && u.status === 'active');
	}

	let projects = $state.raw<Project[] | null>(null);
	let loadFailed = $state<string | null>(null);
	let error = $state<string | null>(null);
	let busy = $state<string | null>(null);
	//: Destination per project row, so two transfers in a row do not inherit
	//: each other's target.
	let destination = $state<Record<string, string>>({});

	async function load() {
		loadFailed = null;
		const { data, error: err } = await settled(
			api.GET('/api/v1/admin/users/{user_id}/projects', {
				params: { path: { user_id: userId } }
			})
		);
		if (err || !data) {
			const message = problemMessage(err, m.admin_transfer_projects_failed());
			if (projects) error = message;
			else loadFailed = message;
			return;
		}
		projects = data;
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
			error = problemMessage(err, m.admin_transfer_failed({ project: project.name }));
			return;
		}
		toast.success(m.admin_transfer_done({ project: project.name }));
		ontransferred?.();
		await load();
	}

	// A transfer moves a project between accounts and the recipient is never asked,
	// so it gets the same courtesy the delete below it gets: say what is about to
	// happen, and to whom, before it happens. `destructive={false}` — nothing is
	// destroyed, and dressing it in red would spend the colour that marks the one
	// action on this page which really is irreversible.
	let confirming = $state<Project | null>(null);
	let confirmOpen = $state(false);
	const emailOf = (id: string) => candidates?.find((c) => c.id === id)?.email ?? '';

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

	{#if candidatesFailed}
		<InlineMessage
			variant="error"
			title={m.admin_transfer_recipients_failed()}
			actionLabel={m.try_again()}
			onAction={() => void loadCandidates()}
		/>
	{/if}

	<QueryState
		loading={!projects}
		loadingMessage={m.user_projects_loading()}
		failed={loadFailed}
		onretry={() => void load()}
	>
		<ul class="divide-y">
			{#each projects ?? [] as project (project.id)}
				<li class="flex flex-wrap items-center justify-between gap-2 py-3 first:pt-0 last:pb-0">
					<div class="min-w-0">
						<p class="truncate text-sm font-medium">{project.name}</p>
						<p class="text-muted-foreground truncate font-mono text-xs">{project.codename}</p>
					</div>
					<div class="flex shrink-0 items-center gap-2">
						<label class="sr-only" for={`dst-${project.id}`}>{m.admin_transfer_to()}</label>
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
							{busy === project.id ? m.admin_transfer_running() : m.admin_transfer()}
						</Button>
					</div>
				</li>
			{/each}
		</ul>
	</QueryState>
</div>

<ConfirmDialog
	bind:open={confirmOpen}
	title={m.admin_transfer_title()}
	description={confirming
		? m.admin_transfer_description({
				project: confirming.name,
				email: emailOf(destination[confirming.id])
			})
		: ''}
	confirmLabel={m.admin_transfer()}
	destructive={false}
	onconfirm={async () => {
		if (confirming) await transfer(confirming);
	}}
/>
