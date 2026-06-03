<script lang="ts">
	import { projectStore } from '$lib/stores/project.svelte';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Textarea } from '$lib/components/ui/textarea';

	// Reactive derived value to check if codename is valid (lowercase and hyphens only)
	let isCodenameValid = $derived(/^[a-z0-9-]+$/.test(projectStore.config.codename));

	function sanitizeCodename() {
		projectStore.config.codename = projectStore.config.codename
			.toLowerCase()
			.replace(/[^a-z0-9-]/g, '-')
			.replace(/-+/g, '-')
			.replace(/^-|-$/g, '');
	}
</script>

<svelte:head>
	<title>General Settings — GHSCI</title>
</svelte:head>

<ConfigSection
	title="General Settings"
	description="Configure the primary identity and metadata of this indicators project."
>
	<div class="space-y-6 max-w-xl">
		<!-- Card Layout -->
		<div class="bg-card text-card-foreground rounded-xl border shadow-sm p-6 space-y-6">
			<!-- Project Name -->
			<div class="space-y-2">
				<Label for="project-name" class="text-sm font-semibold tracking-wide">Project Name</Label>
				<Input
					id="project-name"
					type="text"
					bind:value={projectStore.config.name}
					placeholder="e.g. Las Palmas Healthy City Index"
					class="transition-all duration-200 focus-visible:ring-2 focus-visible:ring-primary"
				/>
				<p class="text-xs text-muted-foreground">
					The human-readable name of the project. Used in maps, titles, and generated reports.
				</p>
			</div>

			<!-- Codename -->
			<div class="space-y-2">
				<Label for="project-codename" class="text-sm font-semibold tracking-wide">Codename</Label>
				<Input
					id="project-codename"
					type="text"
					bind:value={projectStore.config.codename}
					onblur={sanitizeCodename}
					placeholder="e.g. las-palmas"
					class="font-mono text-sm transition-all duration-200 focus-visible:ring-2 focus-visible:ring-primary"
				/>
				{#if !isCodenameValid && projectStore.config.codename}
					<p class="text-xs text-destructive">
						Codename must be lowercase, alphanumeric, and contain hyphens only.
					</p>
				{:else}
					<p class="text-xs text-muted-foreground">
						A URL-safe unique identifier for directories and API endpoints. Left-focus to
						auto-format.
					</p>
				{/if}
			</div>

			<!-- Description -->
			<div class="space-y-2">
				<Label for="project-description" class="text-sm font-semibold tracking-wide"
					>Description</Label
				>
				<Textarea
					id="project-description"
					bind:value={projectStore.config.description}
					placeholder="Describe the scope, datasets, or context of this city analysis..."
					rows={4}
					class="resize-none transition-all duration-200 focus-visible:ring-2 focus-visible:ring-primary"
				/>
				<p class="text-xs text-muted-foreground">
					Optional summary detailing the analytical target or bounds of this study region.
				</p>
			</div>
		</div>

		<!-- Temporal and Spatial Context Card -->
		<div class="bg-card text-card-foreground rounded-xl border shadow-sm p-6 space-y-6">
			<h3 class="text-md font-bold tracking-tight border-b pb-2">Analysis Scope</h3>
			<div class="grid grid-cols-2 gap-4">
				<!-- Target Year -->
				<div class="space-y-2">
					<Label for="project-year" class="text-sm font-semibold tracking-wide">Target Year</Label>
					<Input
						id="project-year"
						type="number"
						bind:value={projectStore.config.target_year}
						placeholder="2026"
						class="transition-all duration-200 focus-visible:ring-2 focus-visible:ring-primary"
					/>
					<p class="text-[11px] text-muted-foreground">
						The year that calculations and population estimates will anchor on.
					</p>
				</div>

				<!-- Country Code -->
				<div class="space-y-2">
					<Label for="project-country" class="text-sm font-semibold tracking-wide"
						>Country Code</Label
					>
					<Input
						id="project-country"
						type="text"
						bind:value={projectStore.config.country.code}
						placeholder="ES"
						maxlength={2}
						class="uppercase font-mono transition-all duration-200 focus-visible:ring-2 focus-visible:ring-primary"
					/>
					<p class="text-[11px] text-muted-foreground">
						ISO 3166-1 alpha-2 code representing the country (e.g. ES, US, AU).
					</p>
				</div>
			</div>
		</div>
	</div>
</ConfigSection>
