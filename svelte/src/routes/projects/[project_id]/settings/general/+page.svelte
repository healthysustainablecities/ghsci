<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { catalogEnumsQuery } from '#lib/api/queries.js';
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import { CountryCodeCombobox, type CountryOption } from '#lib/components/country/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card } from '#lib/components/ui/card/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { FieldError } from '#lib/components/ui/field-error/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { projectStore, restoreDefaultSettings } from '#lib/stores/project.svelte.js';
	import { NEW_PROJECT_GRID } from '#lib/stores/project/defaults.js';
	import * as m from '#lib/paraglide/messages.js';

	const enumsQuery = catalogEnumsQuery();
	const countryCode = $derived((projectStore.config.country?.code ?? '').trim().toUpperCase());
	const countries = $derived(
		(enumsQuery.data as { countries?: CountryOption[] } | undefined)?.countries ?? []
	);
	const countriesFailed = $derived(!enumsQuery.data && enumsQuery.isError);
	// Whether the list has the country is not known before the list is.
	const countriesNotice = $derived(
		enumsQuery.data
			? null
			: countriesFailed
				? m.general_countries_failed()
				: m.general_countries_loading()
	);
	const countryKnown = $derived(countries.some(({ code }) => code.toUpperCase() === countryCode));

	function chooseCountry(code: string): void {
		if (code === countryCode) return;
		projectStore.config.country = { code };
		const { region } = projectStore.config;
		if (region.kind === 'place') region.country_code = code;
	}

	const grid =
		NEW_PROJECT_GRID === 'legacy_grid' ? m.aggregation_standard() : m.aggregation_custom();
	let restoreOpen = $state(false);
	function restoreDefaults() {
		restoreDefaultSettings(projectStore.config);
		toast.success(m.general_defaults_restored());
	}
</script>

<svelte:head>
	<title>{m.general_page_title()}</title>
</svelte:head>

<ConfigSection title={m.settings_section_general()} description={m.general_description()}>
	<div class="max-w-2xl space-y-6">
		<Card as="div" class="space-y-6">
			<div class="space-y-2">
				<Label for="project-name" class="text-sm font-semibold tracking-wide">
					{m.general_name_label()}
				</Label>
				<Input
					id="project-name"
					type="text"
					bind:value={projectStore.config.name}
					aria-invalid={!projectStore.config.name}
					aria-describedby={projectStore.config.name ? 'project-name-hint' : 'project-name-error'}
					placeholder={m.general_name_placeholder()}
					class="transition-all duration-200"
				/>
				{#if projectStore.config.name}
					<p id="project-name-hint" class="text-muted-foreground text-xs">
						{m.general_name_hint()}
					</p>
				{:else}
					<FieldError id="project-name-error" message={m.general_name_missing()} />
				{/if}
			</div>

			<div class="grid gap-4 sm:grid-cols-2">
				<div class="space-y-2">
					<Label for="project-country" class="text-sm font-semibold tracking-wide">
						{m.create_country_label()}
					</Label>
					<CountryCodeCombobox
						id="project-country"
						value={countryCode}
						onchange={chooseCountry}
						{countries}
						notice={countriesNotice}
						aria-describedby="project-country-hint"
					/>
					<div id="project-country-hint" class="text-muted-foreground text-xs">
						<!-- Nothing for the resolved case: the control itself already reads
							 "IT · Italy", and repeating the half of it under the field says
							 the same thing twice. The slot still earns its place for the two
							 states the control CANNOT show — a code that matches no country,
							 and an empty field that needs to say what belongs in it. -->
						{#if countriesFailed}
							<FieldError message={countriesNotice} />
							<Button variant="link" size="xs" class="px-0" onclick={() => enumsQuery.refetch()}>
								{m.try_again()}
							</Button>
						{:else if countriesNotice}
							{countriesNotice}
						{:else if countryCode && !countryKnown}
							<FieldError message={m.create_country_required()} />
						{:else if !countryCode}
							{m.general_country_required()}
						{/if}
					</div>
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
		</Card>

		<Card as="div" class="space-y-3">
			<p class="text-sm font-semibold tracking-wide">{m.general_defaults_title()}</p>
			<p class="text-muted-foreground text-sm">
				{m.general_defaults_description({ grid })}
			</p>
			<Button variant="outline" size="sm" onclick={() => (restoreOpen = true)}>
				{m.general_defaults_button()}
			</Button>
		</Card>
	</div>
</ConfigSection>

<ConfirmDialog
	bind:open={restoreOpen}
	title={m.general_defaults_confirm_title()}
	description={m.general_defaults_confirm_description({ grid })}
	confirmLabel={m.general_defaults_confirm()}
	onconfirm={restoreDefaults}
/>
