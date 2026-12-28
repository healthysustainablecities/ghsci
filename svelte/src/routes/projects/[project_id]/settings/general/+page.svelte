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
	import { NEW_PROJECT_GRID } from '#lib/stores/project/defaults.js';
	import * as m from '#lib/paraglide/messages.js';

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

	const grid =
		NEW_PROJECT_GRID === 'legacy_grid' ? m.aggregation_standard() : m.aggregation_custom();
	let restoreOpen = $state(false);
	function restoreDefaults() {
		restoreDefaultSettings(projectStore.config);
		toast.success(m.general_defaults_restored());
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
	<title>{m.general_page_title()}</title>
</svelte:head>

<ConfigSection title={m.settings_section_general()} description={m.general_description()}>
	<div class="max-w-2xl space-y-6">
		<div class="bg-card text-card-foreground space-y-6 rounded-xl border p-6 shadow-sm">
			<div class="space-y-2">
				<Label for="project-name" class="text-sm font-semibold tracking-wide">
					{m.general_name_label()}
				</Label>
				<Input
					id="project-name"
					type="text"
					bind:value={projectStore.config.name}
					aria-invalid={!projectStore.config.name}
					aria-describedby="project-name-hint"
					placeholder={m.general_name_placeholder()}
					class="transition-all duration-200"
				/>
				<p id="project-name-hint" class="text-muted-foreground text-xs">
					{#if projectStore.config.name}
						{m.general_name_hint()}
					{:else}
						<span class="text-destructive">{m.general_name_missing()}</span>
					{/if}
				</p>
			</div>

			<div class="grid gap-4 sm:grid-cols-2">
				<div class="space-y-2">
					<Label for="project-country" class="text-sm font-semibold tracking-wide">
						{m.general_country_label()}
					</Label>
					<CountryCodeCombobox
						id="project-country"
						bind:value={countryCode}
						{countries}
						aria-describedby="project-country-hint"
					/>
					<p id="project-country-hint" class="text-muted-foreground text-xs">
						<!-- Nothing for the resolved case: the control itself already reads
							 "IT · Italy", and repeating the half of it under the field says
							 the same thing twice. The slot still earns its place for the two
							 states the control CANNOT show — a code that matches no country,
							 and an empty field that needs to say what belongs in it. -->
						{#if normalizedCountry && !countryIsValid}
							<span class="text-destructive">{m.general_country_invalid()}</span>
						{:else if !selectedCountry}
							{m.general_country_required()}
						{/if}
					</p>
				</div>

				<div class="space-y-2">
					<Label for="project-year" class="text-sm font-semibold tracking-wide">
						{m.general_year_label()}
					</Label>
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
				<Label for="project-description" class="text-sm font-semibold tracking-wide">
					{m.general_description_label()}
				</Label>
				<Textarea
					id="project-description"
					bind:value={projectStore.config.description}
					placeholder={m.general_description_placeholder()}
					rows={4}
					class="resize-none transition-all duration-200"
				/>
			</div>
		</div>

		<div class="bg-card text-card-foreground space-y-3 rounded-xl border p-6 shadow-sm">
			<p class="text-sm font-semibold tracking-wide">{m.general_defaults_title()}</p>
			<p class="text-muted-foreground text-sm">
				{m.general_defaults_description({ grid })}
			</p>
			<Button variant="outline" size="sm" onclick={() => (restoreOpen = true)}>
				{m.general_defaults_button()}
			</Button>
		</div>
	</div>
</ConfigSection>

<ConfirmDialog
	bind:open={restoreOpen}
	title={m.general_defaults_confirm_title()}
	description={m.general_defaults_confirm_description({ grid })}
	confirmLabel={m.general_defaults_confirm()}
	onconfirm={restoreDefaults}
/>
