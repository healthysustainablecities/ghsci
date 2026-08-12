<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { withRecentMfa } from '$lib/admin/recentMfa.svelte';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { Button } from '$lib/components/ui/button';
	import { Select } from '$lib/components/ui/select';
	import { InlineMessage } from '$lib/components/ui/inline-message';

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

	// `compact` names the projects and stops there — no transfer controls. The
	// users panel's row drawer needs the NAMES, because deleting an account from
	// that row destroys its projects and "close this account" and "close this
	// account and its two projects" are different decisions. It does not need to
	// hand ownership over in passing: transfer is an irreversible change and it
	// belongs on the account page, a click away, where it is deliberate.
	let { userId, compact = false }: { userId: string; compact?: boolean } = $props();

	// Transfer targets are loaded on first use, never up front: this renders on the
	// account page, which knows one user and would otherwise have to fetch the whole
	// console to fill a dropdown nobody may open.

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
	{:else if compact && projects.length > 0}
		<!-- Names inline, codename beside each: enough to answer "what goes with
			 this account" on one line, in a drawer whose whole point is not to push
			 the accounts either side of it off the screen. -->
		<ul class="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-sm">
			{#each projects as project (project.id)}
				<li class="flex items-baseline gap-1.5">
					<span class="font-medium">{project.name}</span>
					<span class="text-muted-foreground font-mono text-xs">{project.codename}</span>
				</li>
			{/each}
		</ul>
	{:else if projects.length > 0}
		<ul class="divide-y rounded-md border bg-transparent">
			{#each projects as project (project.id)}
				<li class="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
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
