<script lang="ts">
	import { Settings, Map } from '@lucide/svelte';
	import { useQueryClient } from '@tanstack/svelte-query';
	import { Button } from '$lib/components/ui/button';
	import ApplyControl from '$lib/components/apply/ApplyControl.svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { settingsSections } from '$lib/settings/sections';
	import { catalogEnumsQuery } from '$lib/api/queries';
	import ProjectSelector from '$lib/components/project/ProjectSelector.svelte';

	// Show the picker when no project is open, or on an explicit "Switch".
	let browsing = $state(false);

	// One entry point into Settings — the shell's section nav handles the
	// rest, so adding sections never adds dashboard buttons.
	const settingsHref = `/settings/${settingsSections[0].slug}`;

	// API health doubles as the catalog-enums fetch (cached for later forms).
	const enums = catalogEnumsQuery();
	const status = $derived(enums.isLoading ? 'loading' : enums.isError ? 'error' : 'ok');

	const queryClient = useQueryClient();

	function openProject(id: string, identity: { name: string; codename: string }) {
		void projectStore.open(id, identity);
		browsing = false;
	}

	function createProject(name: string) {
		// Refresh the selector's list so the new project shows next time.
		void projectStore
			.create(name)
			.then(() => queryClient.invalidateQueries({ queryKey: ['projects'] }));
		browsing = false;
	}

	function createExample() {
		void projectStore
			.createExample()
			.then(() => queryClient.invalidateQueries({ queryKey: ['projects'] }));
		browsing = false;
	}
</script>

<svelte:head><title>GHSCI — Dashboard</title></svelte:head>

{#if !projectStore.id || browsing}
	<ProjectSelector
		currentId={projectStore.id}
		onopen={openProject}
		oncreate={createProject}
		onexample={createExample}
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
						>{projectStore.config.country.code || 'none'}</span
					>
				</div>
			</div>

			<div class="space-y-2 border-t pt-4">
				<span class="text-muted-foreground text-xs font-medium tracking-wide uppercase"
					>Pipeline</span
				>
				<ApplyControl projectId={projectStore.id} config={projectStore.config} />
				<p class="text-muted-foreground text-xs">
					Applies this project's config — runs the loaders to generate the map layers, then open <a
						href="/explore"
						class="underline">Explore</a
					> to view them.
				</p>
			</div>

			<div class="flex items-center justify-between pt-2">
				<div class="flex items-center gap-4">
					<Button href={settingsHref} variant="default" class="gap-2 shadow-sm">
						<Settings class="size-4" />
						Settings
					</Button>
					<Button href="/explore" variant="outline" class="gap-2">
						<Map class="size-4" />
						Explore map
					</Button>
					<Button variant="ghost" onclick={() => (browsing = true)}>Switch project</Button>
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
