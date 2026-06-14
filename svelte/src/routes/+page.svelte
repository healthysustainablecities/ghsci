<script lang="ts">
	import { api } from '$lib/api/client';
	import { catalogEnumsQuery } from '$lib/api/queries';
	import { problemMessage } from '$lib/api/submit';
	import ProjectSelector from '$lib/components/project/ProjectSelector.svelte';
	import { Button } from '$lib/components/ui/button';
	import { settingsSections } from '$lib/settings/sections';
	import { projectStore } from '$lib/stores/project.svelte';
	import { Calculator, Database, Map, Settings, SlidersHorizontal } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';

	// Show the picker when no project is open, or on an explicit "Switch".
	let browsing = $state(false);
	// Surfaces a failed delete (e.g. 409 while a run is in flight).
	let deleteError = $state<string | null>(null);
	// Surfaces a failed open/create in the selector (e.g. backend unreachable) so a
	// failed open keeps the selector open with a reason instead of silently
	// dropping you onto a blank project.
	let selectorError = $state<string | null>(null);

	// One entry point into Settings — the shell's section nav handles the
	// rest, so adding sections never adds dashboard buttons.
	const settingsHref = `/settings/${settingsSections[0].slug}`;

	// API health doubles as the catalog-enums fetch (cached for later forms).
	const enums = catalogEnumsQuery();
	const status = $derived(enums.isLoading ? 'loading' : enums.isError ? 'error' : 'ok');

	const queryClient = useQueryClient();

	// Each handler awaits the store and closes the selector ONLY on success; on
	// failure it keeps the selector open and surfaces the reason (the previous
	// project, if any, stays active untouched).
	async function openProject(id: string, identity: { name: string; codename: string }) {
		selectorError = null;
		const res = await projectStore.open(id, identity);
		if (res.ok) browsing = false;
		else selectorError = res.message;
	}

	async function createProject(name: string) {
		selectorError = null;
		const res = await projectStore.create(name);
		if (res.ok) {
			await queryClient.invalidateQueries({ queryKey: ['projects'] });
			browsing = false;
		} else selectorError = res.message;
	}

	// Find-or-create: pass the existing example identity (the selector knows it) so
	// we reuse the row instead of minting a duplicate. Idempotent in the store.
	async function openExample(existing?: { id: string; name: string; codename: string }) {
		selectorError = null;
		const res = await projectStore.ensureExampleProject(existing);
		if (res.ok) {
			await queryClient.invalidateQueries({ queryKey: ['projects'] });
			browsing = false;
		} else selectorError = res.message;
	}

	async function deleteProject(id: string, name: string) {
		deleteError = null;
		const { error } = await api.DELETE('/api/v1/projects/{project_id}', {
			params: { path: { project_id: id } }
		});
		if (error) {
			deleteError = problemMessage(error, `Could not delete “${name}”.`);
			return;
		}
		// If the deleted project was open, drop back to the selector.
		if (projectStore.id === id) projectStore.close();
		await queryClient.invalidateQueries({ queryKey: ['projects'] });
	}
</script>

<svelte:head><title>GHSCI — Dashboard</title></svelte:head>

<!-- App-level entry: present in BOTH the selector and active-project states, so
	application preferences (map appearance, saved per-browser) are reachable
	without first opening a project. -->
<header class="flex items-center justify-end px-6 py-3">
	<Button href="/preferences" variant="ghost" size="sm" class="gap-2">
		<SlidersHorizontal class="size-4" />
		Preferences
	</Button>
</header>

{#if !projectStore.id || browsing}
	<ProjectSelector
		currentId={projectStore.id}
		error={selectorError}
		onOpenProject={openProject}
		onCreateProject={createProject}
		onOpenExample={openExample}
		onDeleteProject={deleteProject}
	/>
{:else}
	<main class="mx-auto max-w-3xl px-6 py-20 space-y-10">
		<div class="space-y-2">
			<h1
				class="text-5xl font-black tracking-tight bg-gradient-to-r from-emerald-400 via-teal-500 to-indigo-500 bg-clip-text text-transparent"
			>
				GHSCI
			</h1>
			<p class="text-muted-foreground text-lg">Global Healthy &amp; Sustainable City Indicators</p>
		</div>

		<!-- Active Project Overview Card -->
		<div class="bg-card text-card-foreground rounded-2xl border shadow-lg p-8 space-y-6">
			<div class="flex items-start justify-between">
				<div class="space-y-1">
					<span class="text-xs font-semibold tracking-wider text-emerald-500 uppercase"
						>Active Workspace</span
					>
					<h2 class="text-3xl font-extrabold tracking-tight">
						{projectStore.config.name || 'Unnamed Project'}
					</h2>
					{#if projectStore.config.description}
						<p class="text-muted-foreground text-sm max-w-xl">
							{projectStore.config.description}
						</p>
					{/if}
				</div>

				<div class="text-right">
					<span
						class="inline-flex items-center rounded-full bg-emerald-500/10 px-2.5 py-0.5 text-xs font-semibold text-emerald-400 border border-emerald-500/20"
					>
						{projectStore.config.target_year} Analysis
					</span>
				</div>
			</div>

			<!-- Quick Info Grid -->
			<div class="grid grid-cols-2 gap-4 border-t border-b py-6 text-sm">
				<div>
					<span class="text-muted-foreground block text-xs uppercase font-medium">Codename</span>
					<span class="font-mono text-foreground font-semibold"
						>{projectStore.config.codename || 'none'}</span
					>
				</div>
				<div>
					<span class="text-muted-foreground block text-xs uppercase font-medium">Country</span>
					<span class="font-mono text-foreground font-semibold uppercase"
						>{projectStore.config.region.country_code ||
							projectStore.config.country?.code ||
							'derived'}</span
					>
				</div>
			</div>

			<p class="text-muted-foreground pt-2 text-xs">
				Opening the map ingests and builds its data layers on first view, then rebuilds
				automatically whenever the configuration changes. Indicators are computed on demand from the
				Indicators page once the data is built.
			</p>

			<div class="flex items-center justify-between pt-2">
				<div class="flex items-center gap-4">
					<Button href="/explore" variant="default" class="gap-2 shadow-sm">
						<Map class="size-4" />
						Explore
					</Button>
					<Button href="/indicators" variant="outline" class="gap-2">
						<Calculator class="size-4" />
						Indicators
					</Button>
					<Button href="/data" variant="outline" class="gap-2">
						<Database class="size-4" />
						Data
					</Button>
					<Button href={settingsHref} variant="outline" class="gap-2">
						<Settings class="size-4" />
						Settings
					</Button>
					<Button
						variant="ghost"
						onclick={() => {
							selectorError = null;
							browsing = true;
						}}>Switch project</Button
					>
				</div>

				<span class="text-muted-foreground text-xs flex items-center gap-2">
					<span
						class={status === 'ok'
							? 'h-2 w-2 rounded-full bg-emerald-500'
							: 'h-2 w-2 rounded-full bg-destructive'}
					></span>
					{#if status === 'loading'}Checking API…{:else if status === 'ok'}API connected{:else}API
						offline{/if}
				</span>
			</div>
		</div>
	</main>
{/if}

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
