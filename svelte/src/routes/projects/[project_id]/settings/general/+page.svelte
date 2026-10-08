<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { catalogEnumsQuery } from '#lib/api/queries.js';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { CountryCodeCombobox, type CountryOption } from '#lib/components/country/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { projectStore, restoreDefaultSettings } from '#lib/stores/project.svelte.js';

	const enumsQuery = catalogEnumsQuery();
	let countryCode = $state(projectStore.config.country?.code ?? '');
	const countries = $derived(
		((enumsQuery.data as { countries?: { code: string; name: string }[] } | undefined)?.countries ??
			[]) as CountryOption[]
	);
	const normalizedCountry = $derived(countryCode.trim().toUpperCase());
	const selectedCountry = $derived(
		countries.find((country) => country.code.toUpperCase() === normalizedCountry)
	);
	const countryIsValid = $derived(/^[A-Z]{2}$/.test(normalizedCountry) && Boolean(selectedCountry));

	function normalizeCountryCode(value: string): string {
		return value
			.trim()
			.toUpperCase()
			.replace(/[^A-Z]/g, '')
			.slice(0, 2);
	}

	$effect(() => {
		const storeCode = projectStore.config.country?.code ?? '';
		if (storeCode.toUpperCase() !== countryCode.toUpperCase()) {
			countryCode = storeCode;
		}
	});

	let restoreOpen = $state(false);
	function restoreDefaults() {
		restoreDefaultSettings(projectStore.config);
		toast.success('Default settings restored.');
	}

	$effect(() => {
		const code = normalizeCountryCode(countryCode);
		const storeCode = projectStore.config.country?.code ?? '';
		if (code === storeCode.toUpperCase()) return;
		projectStore.config.country = code ? { code } : null;
		if (projectStore.config.region.kind === 'place') {
			projectStore.config.region.country_code = code || undefined;
		}
	});
</script>

<svelte:head>
	<title>General Settings — GHSCI</title>
</svelte:head>

<ConfigSection
	title="General"
	description="Configure the primary identity and metadata of this indicators project."
>
	<div class="max-w-2xl space-y-6">
		<div class="bg-card text-card-foreground space-y-6 rounded-xl border p-6 shadow-sm">
			<div class="space-y-2">
				<Label for="project-name" class="text-sm font-semibold tracking-wide">Project name</Label>
				<Input
					id="project-name"
					type="text"
					bind:value={projectStore.config.name}
					placeholder="e.g. Las Palmas Healthy City Index"
					class="transition-all duration-200"
				/>
				<p class="text-xs text-muted-foreground">
					The human-readable name of the project. Used in maps, titles, and generated reports.
				</p>
			</div>

			<div class="grid gap-4 sm:grid-cols-2">
				<div class="space-y-2">
					<Label for="project-country" class="text-sm font-semibold tracking-wide"
						>Country code</Label
					>
					<CountryCodeCombobox
						id="project-country"
						bind:value={countryCode}
						{countries}
						required
						placeholder="Select country"
					/>
					<p class="text-muted-foreground text-xs">
						<!-- Nothing for the resolved case: the control itself already reads
							 "IT · Italy", and repeating the half of it under the field says
							 the same thing twice. The slot still earns its place for the two
							 states the control CANNOT show — a code that matches no country,
							 and an empty field that needs to say what belongs in it. -->
						{#if normalizedCountry && !countryIsValid}
							<span class="text-destructive">Choose a country from the list.</span>
						{:else if !selectedCountry}
							Required ISO 3166-1 alpha-2 country.
						{/if}
					</p>
				</div>

				<div class="space-y-2">
					<Label for="project-year" class="text-sm font-semibold tracking-wide">Target year</Label>
					<Input
						id="project-year"
						type="number"
						min="1900"
						max="2100"
						step="1"
						bind:value={projectStore.config.target_year}
						placeholder="2026"
						class="transition-all duration-200"
					/>
				</div>
			</div>

			<div class="space-y-2">
				<Label for="project-description" class="text-sm font-semibold tracking-wide"
					>Description</Label
				>
				<Textarea
					id="project-description"
					bind:value={projectStore.config.description}
					placeholder="Describe the scope, datasets, or context of this city analysis..."
					rows={4}
					class="resize-none transition-all duration-200"
				/>
				<p class="text-xs text-muted-foreground">
					Optional summary detailing the analytical target or bounds of this study region.
				</p>
			</div>
		</div>

		<div class="bg-card text-card-foreground space-y-3 rounded-xl border p-6 shadow-sm">
			<p class="text-sm font-semibold tracking-wide">Default settings</p>
			<p class="text-muted-foreground text-sm">
				Puts every analysis option back to its default, on every settings page. With the defaults,
				your results reproduce legacy GHSCI 4.16's. Your project's name, study area, map projection
				and data sources stay as they are.
			</p>
			<Button variant="outline" size="sm" onclick={() => (restoreOpen = true)}>
				Restore default settings
			</Button>
		</div>
	</div>
</ConfigSection>

<ConfirmDialog
	bind:open={restoreOpen}
	title="Restore default settings?"
	description="Every analysis option goes back to its default: the grid, the acquisition buffer, the street network, population, open space and indicator settings. Your next run recalculates every result."
	confirmLabel="Restore defaults"
	onconfirm={restoreDefaults}
/>
