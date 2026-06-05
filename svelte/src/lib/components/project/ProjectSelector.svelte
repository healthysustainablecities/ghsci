<script lang="ts">
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { projectsQuery } from '$lib/api/queries';
	import { LAS_PALMAS_CODENAME } from '$lib/stores/project.svelte';

	// Self-contained project picker: fetches its own list (cached/deduped via the
	// query layer) and emits the chosen action. The parent wires these to the
	// project store (open / create / example) — the component stays store-agnostic.
	let {
		currentId = '',
		onopen,
		oncreate,
		onexample
	}: {
		currentId?: string;
		onopen: (id: string, identity: { name: string; codename: string }) => void;
		oncreate: (name: string) => void;
		onexample: () => void;
	} = $props();

	type ProjectRow = {
		project_id: string;
		codename: string;
		name: string;
		created_at: string;
	};

	let newName = $state('');

	const query = projectsQuery();
	const projects = $derived((query.data ?? []) as ProjectRow[]);
	const status = $derived(query.isLoading ? 'loading' : query.isError ? 'error' : 'ok');

	function create(event: SubmitEvent) {
		event.preventDefault();
		const name = newName.trim();
		if (!name) return;
		oncreate(name);
	}

	// Open the bundled example — reuse it if it already exists (find-or-create),
	// so clicking twice never duplicates it or clashes on its codename.
	function openExample() {
		const existing = projects.find((p) => p.codename === LAS_PALMAS_CODENAME);
		if (existing) onopen(existing.project_id, { name: existing.name, codename: existing.codename });
		else onexample();
	}

	const fmtDate = (iso: string) =>
		new Date(iso).toLocaleDateString(undefined, {
			year: 'numeric',
			month: 'short',
			day: 'numeric'
		});
</script>

<main class="mx-auto max-w-2xl space-y-8 px-6 py-20">
	<div class="space-y-2">
		<h1
			class="bg-gradient-to-r from-emerald-400 via-teal-500 to-indigo-500 bg-clip-text text-4xl font-black tracking-tight text-transparent"
		>
			GHSCI
		</h1>
		<p class="text-muted-foreground">Choose a project to open, or create a new one.</p>
	</div>

	<!-- Existing projects -->
	<section class="bg-card text-card-foreground space-y-4 rounded-2xl border p-6 shadow-sm">
		<h2 class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">Projects</h2>

		{#if status === 'loading'}
			<p class="text-muted-foreground text-sm">Loading…</p>
		{:else if status === 'error'}
			<p class="text-destructive text-sm">Could not reach the API. Is the backend running?</p>
		{:else if projects.length === 0}
			<p class="text-muted-foreground text-sm">No projects yet — create your first below.</p>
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
							</p>
							<p class="text-muted-foreground truncate font-mono text-xs">
								{p.codename} · {fmtDate(p.created_at)}
							</p>
						</div>
						<Button
							variant="outline"
							onclick={() => onopen(p.project_id, { name: p.name, codename: p.codename })}
							>Open</Button
						>
					</li>
				{/each}
			</ul>
		{/if}
	</section>

	<!-- New project (name only; the rest is filled in the General section) -->
	<form
		onsubmit={create}
		class="bg-card text-card-foreground space-y-3 rounded-2xl border p-6 shadow-sm"
	>
		<Label for="new-project-name" class="text-sm font-semibold">New project</Label>
		<div class="flex gap-3">
			<Input
				id="new-project-name"
				placeholder="e.g. Las Palmas Healthy City Index"
				bind:value={newName}
			/>
			<Button type="submit" disabled={!newName.trim()}>Create</Button>
		</div>
		<p class="text-muted-foreground text-xs">
			Country, year and the rest are configured afterwards in Settings.
		</p>
	</form>

	<!-- New here? Open a complete, ready-to-explore example. -->
	<div class="flex items-center justify-between gap-4 rounded-2xl border border-dashed px-6 py-4">
		<p class="text-muted-foreground text-sm">
			New here? Explore a complete example — <span class="text-foreground font-medium"
				>Las Palmas de Gran Canaria</span
			>.
		</p>
		<Button variant="outline" onclick={openExample}>Open example</Button>
	</div>
</main>
