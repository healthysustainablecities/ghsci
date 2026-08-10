<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { withRecentMfa } from '$lib/admin/recentMfa.svelte';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { Button } from '$lib/components/ui/button';
	import { InlineMessage } from '$lib/components/ui/inline-message';

	// What one account owns, and the one thing that can be done about it without
	// destroying anything: hand a project to somebody else.
	//
	// This is the panel an administrator reads BEFORE deciding to delete. "Close
	// this account" and "close this account and its four projects" are different
	// decisions, and the user table alone cannot tell them apart.

	type Candidate = { id: string; email: string };
	type Project = { id: string; codename: string; name: string };

	// `candidates` is optional: the users panel already holds every account, so
	// it passes the list; the detail page has only one user and would otherwise
	// have to fetch the whole console to render a dropdown nobody may open. When
	// it is omitted they are loaded on first use — see `transferTargets`.
	let { userId, email, candidates }: { userId: string; email: string; candidates?: Candidate[] } =
		$props();

	let fetchedCandidates = $state<Candidate[] | null>(null);
	const transferTargets = $derived(candidates ?? fetchedCandidates ?? []);

	async function loadCandidates() {
		if (candidates !== undefined || fetchedCandidates !== null) return;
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

	const warning = $derived(
		`Deleting this account deletes all ${projects.length} ` +
			`${projects.length === 1 ? 'project' : 'projects'} below. ` +
			'Transfer any that should outlive it.'
	);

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
				params: { path: { project_id: project.id } },
				// The key is ours to choose and must be STABLE for this pair: a retry
				// after a timeout has to resume the same operation, not start a second
				// one copying the same files again.
				body: { dst_owner_id: to, idempotency_key: `admin-transfer:${project.id}:${to}` } as never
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
</script>

<div class="space-y-2">
	{#if error}
		<InlineMessage variant="error" title={error} />
	{/if}

	{#if loading}
		<p class="text-muted-foreground text-sm">Loading projects…</p>
	{:else if projects.length === 0}
		<p class="text-muted-foreground text-sm">
			{email} owns no projects — deleting this account destroys no project data.
		</p>
	{:else}
		<!-- One text node, not three interpolations in a sentence: a screen reader
			 announces it as one sentence, and a test can match on it. -->
		<p class="text-muted-foreground text-xs">{warning}</p>
		<ul class="divide-y rounded-md border bg-transparent">
			{#each projects as project (project.id)}
				<li class="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
					<div class="min-w-0">
						<p class="truncate text-sm font-medium">{project.name}</p>
						<p class="text-muted-foreground truncate font-mono text-xs">{project.codename}</p>
					</div>
					<div class="flex shrink-0 items-center gap-2">
						<label class="sr-only" for={`dst-${project.id}`}>Transfer to</label>
						<select
							id={`dst-${project.id}`}
							bind:value={destination[project.id]}
							class="border-input bg-background h-8 rounded-md border px-2 text-sm"
							onfocus={loadCandidates}
							onpointerdown={loadCandidates}
						>
							<option value="">Transfer to…</option>
							{#each transferTargets as candidate (candidate.id)}
								<option value={candidate.id}>{candidate.email}</option>
							{/each}
						</select>
						<Button
							variant="outline"
							size="sm"
							disabled={busy === project.id || !destination[project.id]}
							onclick={() => transfer(project)}
						>
							Transfer
						</Button>
					</div>
				</li>
			{/each}
		</ul>
	{/if}
</div>
