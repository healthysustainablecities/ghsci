<script lang="ts">
	import { browser } from '$app/env';
	import { Loader2 } from '@lucide/svelte';
	import { problemMessage } from '#lib/api/submit.js';
	import { CountryCodeCombobox, type CountryOption } from '#lib/components/country/index.js';
	import PlaceSearch, { type PlaceCandidate } from '#lib/components/region/PlaceSearch.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { pinPlace, placeRegion } from '#lib/region/place.js';
	import type { ProjectCreateInput } from '#lib/stores/project.svelte.js';
	import { DEFAULT_REGION_BUFFER_M } from '#lib/stores/project/defaults.js';
	import { cn } from '#lib/utils.js';

	// A new project of the caller's own. The study area is searched for here, as a
	// city or area: picking one names the project (until the name is edited) and
	// sets its country, and the project starts with that boundary, resolved the
	// same way the Region settings page resolves a pick. Drawing or uploading a
	// boundary happens in Region settings instead, so that path asks only for a
	// name, a country and a year, and lands there.
	//
	// The button is never disabled for an invalid form (only while it works): a
	// disabled button cannot say what is missing, so the errors appear on submit.
	let {
		countries = [],
		chrome,
		onCreateProject
	}: {
		countries?: CountryOption[];
		/** `card` on the projects page when there are none; `plain` in the dialog,
		 *  whose title already names the task. */
		chrome: 'card' | 'plain';
		onCreateProject: (
			input: ProjectCreateInput,
			options: { drawBoundary: boolean }
		) => void | Promise<void>;
	} = $props();

	const uid = $props.id();
	const currentYear = new Date().getFullYear();

	let drawBoundary = $state(false);
	let placeText = $state('');
	let picked = $state<PlaceCandidate | null>(null);
	let name = $state('');
	let nameEdited = $state(false);
	let countryCode = $state(browserCountry());
	let targetYear = $state<number | string>(currentYear);
	let submitted = $state(false);
	let working = $state(false);
	let failure = $state<string | null>(null);

	// A pick stands only while the field still shows it: typing again searches anew.
	const place = $derived(picked && placeText === picked.display_name ? picked : null);
	const yearValue = $derived(Number(targetYear));
	const nameError = $derived(submitted && !name.trim());
	const placeError = $derived(submitted && !drawBoundary && !place);
	const countryError = $derived(
		submitted && drawBoundary && !countries.some((c) => c.code === countryCode)
	);
	const yearError = $derived(
		submitted && !(Number.isInteger(yearValue) && yearValue >= 1900 && yearValue <= 2100)
	);

	/** The country the browser's language names, when it is one the list offers. */
	function browserCountry(): string {
		if (!browser) return '';
		try {
			return new Intl.Locale(navigator.language).maximize().region ?? '';
		} catch {
			return '';
		}
	}

	function onPick(candidate: PlaceCandidate) {
		picked = candidate;
		if (!nameEdited) name = candidate.display_name.split(',')[0].trim();
	}

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		submitted = true;
		failure = null;
		if (nameError || placeError || countryError || yearError) return;
		working = true;
		try {
			const base = { name: name.trim(), targetYear: yearValue };
			if (drawBoundary || !place) {
				await onCreateProject({ ...base, countryCode }, { drawBoundary: true });
				return;
			}
			const pinned = await pinPlace(placeRegion(place, DEFAULT_REGION_BUFFER_M));
			const country = pinned.countryCode ?? place.country_code?.toUpperCase() ?? '';
			await onCreateProject(
				{ ...base, countryCode: country, region: pinned.region },
				{ drawBoundary: false }
			);
		} catch (error) {
			failure = problemMessage(error, m.create_place_failed());
		} finally {
			working = false;
		}
	}
</script>

<form
	onsubmit={submit}
	novalidate
	aria-labelledby={chrome === 'card' ? `${uid}-title` : undefined}
	class={cn(
		chrome === 'card' && 'bg-card text-card-foreground flex flex-col rounded-2xl border shadow-sm'
	)}
>
	{#if chrome === 'card'}
		<div class="space-y-1 px-5 pt-5">
			<h3 id="{uid}-title" class="text-[0.9375rem] font-semibold">{m.create_own_title()}</h3>
			<p class="text-muted-foreground text-sm">
				{drawBoundary ? m.create_intro_manual() : m.create_intro_search()}
			</p>
		</div>
	{/if}

	<div class={cn('space-y-4', chrome === 'card' && 'flex-1 px-5 pt-4 pb-5')}>
		{#if !drawBoundary}
			<div class="space-y-2">
				<Label for="{uid}-place">{m.create_place_label()}</Label>
				<PlaceSearch
					id="{uid}-place"
					label={m.create_place_label()}
					bind:value={placeText}
					onselect={onPick}
				/>
				{#if placeError}
					<p class="text-destructive text-xs" role="alert">{m.create_place_required()}</p>
				{/if}
				<Button
					type="button"
					variant="link"
					class="h-auto px-0 text-[0.8125rem]"
					onclick={() => {
						drawBoundary = true;
						submitted = false;
					}}
				>
					{m.create_draw_instead()}
				</Button>
			</div>
		{/if}

		<div class="grid grid-cols-[minmax(0,1fr)_7rem] gap-4">
			<div class="space-y-2">
				<Label for="{uid}-name">{m.create_name_label()}</Label>
				<Input
					id="{uid}-name"
					autocomplete="off"
					placeholder={m.create_name_placeholder()}
					bind:value={name}
					oninput={() => (nameEdited = true)}
					aria-invalid={nameError || undefined}
					aria-describedby={nameError ? `${uid}-name-error` : undefined}
				/>
				{#if nameError}
					<p id="{uid}-name-error" class="text-destructive text-xs">{m.create_name_required()}</p>
				{/if}
			</div>
			<div class="space-y-2">
				<Label for="{uid}-year">{m.create_year_label()}</Label>
				<Input
					id="{uid}-year"
					type="number"
					inputmode="numeric"
					min="1900"
					max="2100"
					step="1"
					class="tabular-nums"
					bind:value={targetYear}
					aria-invalid={yearError || undefined}
					aria-describedby={yearError ? `${uid}-year-error` : undefined}
				/>
				{#if yearError}
					<p id="{uid}-year-error" class="text-destructive text-xs">{m.create_year_invalid()}</p>
				{/if}
			</div>
		</div>

		{#if drawBoundary}
			<div class="space-y-2">
				<Label for="{uid}-country">{m.create_country_label()}</Label>
				<CountryCodeCombobox
					id="{uid}-country"
					bind:value={countryCode}
					{countries}
					aria-describedby={countryError ? `${uid}-country-error` : undefined}
				/>
				{#if countryError}
					<p id="{uid}-country-error" class="text-destructive text-xs">
						{m.create_country_required()}
					</p>
				{/if}
			</div>
			<Button
				type="button"
				variant="link"
				class="h-auto px-0 text-[0.8125rem]"
				onclick={() => {
					drawBoundary = false;
					submitted = false;
				}}
			>
				{m.create_search_instead()}
			</Button>
		{/if}

		{#if failure}
			<p class="text-destructive text-sm" role="alert">{failure}</p>
		{/if}
	</div>

	<div class={cn('flex justify-end', chrome === 'card' ? 'border-t px-5 py-3' : 'pt-5')}>
		<Button type="submit" disabled={working} aria-busy={working}>
			{#if working}
				<Loader2 class="size-4 animate-spin" aria-hidden="true" />
			{/if}
			{drawBoundary ? m.create_submit_draw() : m.create_submit()}
		</Button>
	</div>
</form>
