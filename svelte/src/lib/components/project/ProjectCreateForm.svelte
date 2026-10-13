<script lang="ts">
	import { CountryCodeCombobox, type CountryOption } from '#lib/components/country/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import type { ProjectCreateInput } from '#lib/stores/project.svelte.js';
	import { Check } from '@lucide/svelte';

	let {
		onCreateProject,
		countries = []
	}: {
		onCreateProject: (input: ProjectCreateInput) => void;
		countries?: CountryOption[];
	} = $props();

	const currentYear = new Date().getFullYear();
	let name = $state('');
	let countryCode = $state('');
	let targetYear = $state(currentYear);

	const normalizedCountry = $derived(countryCode.trim().toUpperCase());
	const normalizedName = $derived(name.trim());
	const yearValue = $derived(Number(targetYear));
	const yearIsValid = $derived(
		Number.isInteger(yearValue) && yearValue >= 1900 && yearValue <= 2100
	);
	const matchedCountry = $derived(
		countries.find((country) => country.code.toUpperCase() === normalizedCountry)
	);
	const countryIsValid = $derived(/^[A-Z]{2}$/.test(normalizedCountry) && Boolean(matchedCountry));
	const detailsAreValid = $derived(Boolean(normalizedName) && countryIsValid && yearIsValid);

	function submit(event: SubmitEvent) {
		event.preventDefault();
		if (!detailsAreValid) return;
		onCreateProject({
			name: normalizedName,
			countryCode: normalizedCountry,
			targetYear: yearValue
		});
	}
</script>

<form
	onsubmit={submit}
	class="bg-card text-card-foreground overflow-hidden rounded-2xl border shadow-sm"
>
	<div class="space-y-4 p-6">
		<div class="space-y-2">
			<Label for="new-project-name">Project name</Label>
			<Input
				id="new-project-name"
				placeholder="e.g. Turin Healthy City Index"
				autocomplete="off"
				bind:value={name}
			/>
		</div>

		<div class="grid gap-4 sm:grid-cols-2">
			<div class="space-y-2">
				<Label for="new-project-country">Country code</Label>
				<CountryCodeCombobox
					id="new-project-country"
					bind:value={countryCode}
					{countries}
					aria-describedby="new-project-country-hint"
					placeholder="Select country"
				/>
				<p id="new-project-country-hint" class="text-muted-foreground text-xs">
					{#if normalizedCountry && !countryIsValid}
						<span class="text-destructive">Choose a country from the list.</span>
					{:else if matchedCountry}
						{matchedCountry.name}
					{:else}
						Required ISO 3166-1 alpha-2 country.
					{/if}
				</p>
			</div>

			<div class="space-y-2">
				<Label for="new-project-year">Target year</Label>
				<Input
					id="new-project-year"
					type="number"
					min="1900"
					max="2100"
					step="1"
					bind:value={targetYear}
				/>
				{#if !yearIsValid}
					<p class="text-destructive text-xs">Use a whole year from 1900 to 2100.</p>
				{:else}
					<p class="text-muted-foreground text-xs">Used by data loaders and reports.</p>
				{/if}
			</div>
		</div>
	</div>

	<footer class="flex justify-end border-t px-6 py-3">
		<Button type="submit" disabled={!detailsAreValid}>
			<Check class="size-4" />
			Create project
		</Button>
	</footer>
</form>
