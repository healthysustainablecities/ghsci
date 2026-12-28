<script lang="ts">
	import { Check, ChevronsUpDown } from '@lucide/svelte';
	import * as Command from '#lib/components/ui/command/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import { SearchField } from '#lib/components/ui/search-field/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { compareText } from '#lib/utils.js';

	export type CountryOption = {
		code: string;
		name: string;
	};

	let {
		id,
		value = $bindable(''),
		countries = [],
		notice,
		'aria-describedby': describedBy,
		onchange
	}: {
		id?: string;
		value?: string;
		countries?: CountryOption[];
		/** Why there is no country to choose from, while there is none. */
		notice?: string | null;
		'aria-describedby'?: string;
		onchange?: (code: string) => void;
	} = $props();

	let open = $state(false);
	let search = $state('');

	const normalizedValue = $derived(value.trim().toUpperCase());
	const sortedCountries = $derived([...countries].sort((a, b) => compareText(a.name, b.name)));
	const selectedCountry = $derived(
		sortedCountries.find((country) => country.code.toUpperCase() === normalizedValue)
	);
	// What the button shows.
	const shown = $derived(
		selectedCountry
			? `${selectedCountry.code} · ${selectedCountry.name}`
			: normalizedValue || m.country_select()
	);
	// The name replaces the button's text, so it carries the field and that text
	// word for word: a screen reader hears which country is set, and a voice-control
	// user can say what they see (WCAG 2.5.3; axe's label-content-name-mismatch).
	const name = $derived(m.country_code_set({ country: shown }));
	const filteredCountries = $derived(
		sortedCountries
			.map((country) => ({ country, score: countrySearchScore(country, search) }))
			.filter((item) => item.score > 0)
			.sort((a, b) => b.score - a.score || compareText(a.country.name, b.country.name))
			.map((item) => item.country)
	);

	function choose(code: string): void {
		value = code.toUpperCase();
		onchange?.(value);
		open = false;
	}

	function countrySearchScore(country: CountryOption, rawSearch: string): number {
		const query = rawSearch.trim().toLowerCase();
		if (!query) return 1;

		const countryCode = country.code.toLowerCase();
		const countryName = country.name.toLowerCase();
		const nameWords = countryName.split(/[\s,.'()-]+/).filter(Boolean);

		if (countryCode === query) return 100;
		if (countryCode.startsWith(query)) return 90;
		if (countryName === query) return 80;
		if (countryName.startsWith(query)) return 70;
		if (nameWords.some((part) => part.startsWith(query))) return 60;
		if (query.length > 2 && countryName.includes(query)) return 40;
		return 0;
	}
</script>

<Popover.Root bind:open>
	<!-- A button, so no `aria-required` (axe: aria-allowed-attr). Nor a combobox:
		 it opens a dialog that holds its own search combobox. A required field says
		 so in the hint it is described by. -->
	<Popover.Trigger
		{id}
		aria-describedby={describedBy}
		aria-label={name}
		data-slot="country-code-combobox"
		class="border-input bg-background hover:bg-accent focus-visible:border-ring focus-visible:ring-ring dark:bg-input/30 flex h-8 w-full min-w-0 items-center justify-between pointer-coarse:h-11 gap-2 rounded-lg border px-2.5 py-1 text-left text-sm outline-hidden transition-colors focus-visible:ring-2 disabled:pointer-events-none disabled:opacity-50"
	>
		<span class="min-w-0 truncate">
			{#if selectedCountry}
				<span class="font-mono">{selectedCountry.code}</span>
				<span class="text-muted-foreground"> · {selectedCountry.name}</span>
			{:else if normalizedValue}
				<span class="font-mono">{normalizedValue}</span>
			{:else}
				<span class="text-muted-foreground">{m.country_select()}</span>
			{/if}
		</span>
		<ChevronsUpDown class="text-muted-foreground size-3.5 shrink-0" />
	</Popover.Trigger>

	<Popover.Content
		align="start"
		sideOffset={6}
		class="bg-popover text-popover-foreground z-50 w-[var(--bits-floating-anchor-width)] min-w-[18rem] overflow-hidden rounded-lg border shadow-md outline-hidden"
	>
		<Command.Root
			class="flex max-h-[22rem] flex-col"
			label={m.country_choose()}
			shouldFilter={false}
		>
			<SearchField class="rounded-none border-0 border-b focus-within:ring-0">
				{#snippet input()}
					<Command.Input
						bind:value={search}
						placeholder={m.country_search()}
						class="h-full min-w-0 flex-1"
					/>
				{/snippet}
			</SearchField>

			<!-- `Command.List` IS the listbox, so the empty line is its sibling, not its
				 child — a non-option inside a listbox is read as one. Viewport is what
				 `Command.Input`'s `aria-controls` resolves to. -->
			<Command.List class="overflow-y-auto">
				<Command.Viewport class="p-1">
					{#each filteredCountries as country (country.code)}
						<Command.Item
							value={`${country.code} ${country.name}`}
							onSelect={() => choose(country.code)}
							class="data-selected:bg-accent data-selected:text-accent-foreground flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm"
						>
							<span class="w-8 shrink-0 font-mono text-xs">{country.code}</span>
							<span class="min-w-0 flex-1 truncate">{country.name}</span>
							{#if normalizedValue === country.code.toUpperCase()}
								<Check class="size-4 shrink-0" />
							{/if}
						</Command.Item>
					{/each}
				</Command.Viewport>
			</Command.List>
			<Command.Empty>{notice ?? m.country_none()}</Command.Empty>
		</Command.Root>
	</Popover.Content>
</Popover.Root>
