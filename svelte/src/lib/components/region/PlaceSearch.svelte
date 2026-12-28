<script lang="ts">
	import { MapPin, Search } from '@lucide/svelte';
	import * as Command from '#lib/components/ui/command/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { placeSearchQuery } from '#lib/api/queries.js';
	import { problemOf } from '#lib/api/submit.js';
	import { formatNumber } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';

	export type PlaceCandidate = {
		display_name: string;
		osm_type?: string | null;
		osm_id?: number | null;
		country_code?: string | null;
		place_type?: string | null;
		area_sqkm?: number | null;
	};

	let {
		id = 'region-search',
		value = $bindable(''),
		applied = '',
		label = m.region_search_label(),
		onselect
	}: {
		/** Names the field for a `<Label for>` and for anything that sends focus
		 *  here — the "Re-select the place" action does exactly that, and without a
		 *  real id it has nothing to focus. */
		id?: string;
		/** The text in the field. Bindable so the page can show the applied name. */
		value?: string;
		/** The place name already applied to the project. Text that equals it is a
		 *  name that has been chosen, not a search. */
		applied?: string;
		/** The field's accessible name: the visible label beside it, so a screen
		 *  reader says what the page says. */
		label?: string;
		onselect: (candidate: PlaceCandidate) => void;
	} = $props();

	// Deliberately unfiltered by country. The editor this replaces had a country
	// field "to narrow the place search", but a filter the user did not choose can
	// only ever hide the right answer — a project in Spain looking for a Portuguese
	// city got an empty list and no reason why. Ranking plus the country on every
	// row does the same job without the dead end.

	// Three characters, matching the endpoint's own minimum: shorter prefixes match
	// half a continent and spend the geocoder's shared 1 req/s budget on a list
	// nobody can choose from.
	const MIN_CHARS = 3;
	const DEBOUNCE_MS = 350;

	let debounced = $state('');
	// The name already settled on: seeded from the saved region, set locally the
	// moment a candidate is picked, and re-adopted whenever the page applies or
	// restores a different region. All three put text in the field that was chosen
	// rather than typed, and without this the field searches for the place it is
	// already displaying — one wasted trip through a 1 req/s upstream per pick, per
	// restore, and per visit to the tab. Typing anything else lifts it.
	let settled = $state('');
	// Seeded on mount and re-synced only when `applied` actually moves, so a local
	// `choose()` is not clobbered while the page's own apply is still in flight.
	let lastApplied: string | undefined;
	$effect(() => {
		if (applied === lastApplied) return;
		lastApplied = applied;
		settled = applied.trim();
	});
	// The same debounce idiom as the aggregation editor's grain field. A dedicated
	// helper would be one indirection over four lines that read fine here.
	$effect(() => {
		const next = value.trim();
		const timer = setTimeout(() => (debounced = next), DEBOUNCE_MS);
		return () => clearTimeout(timer);
	});

	const query = placeSearchQuery(() =>
		debounced.length >= MIN_CHARS && debounced !== settled
			? { query: debounced, countryCode: null }
			: null
	);

	const candidates = $derived((query.data?.candidates ?? []) as PlaceCandidate[]);
	const filteredOut = $derived(query.data?.filtered_out ?? 0);
	// A dead geocoder answers 503; anything else is the user's query. The two want
	// different words, and before the search endpoint existed they were the same
	// 400, which is why an outage used to read as "no such place".
	const unavailable = $derived(problemOf(query.error)?.code === 'geocoder_unavailable');
	const searching = $derived(query.isFetching);
	const tooShort = $derived(value.trim().length > 0 && value.trim().length < MIN_CHARS);
	// A search has actually been asked for: long enough, and not just the name that
	// is already settled on.
	const searched = $derived(debounced.length >= MIN_CHARS && debounced !== settled);
	// Whether a VERDICT can be stated. `Command.Empty` shows whenever no options
	// are mounted, which includes the whole time the first request is in flight and
	// the whole time the geocoder is down — so ungated it says "No places match
	// that name." about a search nobody has finished, which is the exact sentence
	// an outage used to produce before the endpoint could tell the two apart.
	const answered = $derived(searched && !searching && !unavailable);

	// Announced politely so a screen-reader user learns the search returned without
	// moving focus. The query is part of the sentence on purpose: `aria-live` fires
	// on a text CHANGE, so a constant string is announced once per page visit and
	// two searches that both return three rows would otherwise be silent.
	const announcement = $derived.by(() => {
		if (!answered) return '';
		if (candidates.length === 1) return m.region_search_count_one({ query: debounced });
		if (candidates.length > 0) {
			return m.region_search_count_many({ count: String(candidates.length), query: debounced });
		}
		return filteredOut > 0 ? m.region_search_no_boundary() : m.region_search_no_match();
	});

	function choose(candidate: PlaceCandidate): void {
		value = candidate.display_name;
		debounced = candidate.display_name;
		settled = candidate.display_name;
		onselect(candidate);
	}

	/** The row's area is a disambiguator — municipality or province? — so it never
	 *  needs decimals. But rounding to none turns a 0.2 km² hamlet into "0 km²",
	 *  which reads as a failed measurement rather than a small place. */
	function areaLabel(areaSqkm: number): string {
		if (areaSqkm < 1) return '<1';
		return formatNumber(areaSqkm, { maximumFractionDigits: 0 });
	}

	/** "Las Palmas de Gran Canaria, Canarias, España" reads as a name plus its
	 *  context; the name is what distinguishes two candidates at a glance. */
	function splitName(displayName: string): { name: string; context: string } {
		const [name, ...rest] = displayName.split(',');
		return { name: name.trim(), context: rest.join(',').trim() };
	}
</script>

<!-- `shouldFilter={false}`: the candidates are already ranked by the geocoder, and
	 bits-ui's client-side filter would score them against the typed string and hide
	 the ones that do not contain it — typing "turin" would drop "Torino". -->
<Command.Root {label} shouldFilter={false} class="gap-0">
	<div
		class="border-input bg-background focus-within:border-ring has-[:focus-visible]:ring-ring/50 flex h-9 items-center gap-2 rounded-lg border px-3 transition-colors has-[:focus-visible]:ring-3"
	>
		<Search class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
		<Command.Input
			{id}
			bind:value
			placeholder={m.region_search_placeholder()}
			class="h-full w-full bg-transparent text-sm outline-hidden"
		/>
		{#if searching}
			<LoadingState size="inline" class="shrink-0 text-xs" message={m.region_search_loading()} />
		{/if}
	</div>

	{#if tooShort}
		<p class="text-muted-foreground mt-2 text-xs">{m.region_search_min_chars()}</p>
	{:else if unavailable}
		<InlineMessage
			class="mt-2"
			variant="warning"
			title={m.region_search_unavailable()}
			actionLabel={m.region_search_retry()}
			onAction={() => query.refetch()}
		/>
	{/if}

	<!-- The list stays MOUNTED even with nothing to show. bits-ui hardcodes
		 `aria-expanded="true"` on the input and derives its `aria-controls` from the
		 viewport, so a list that only exists once results arrive leaves the combobox
		 claiming a popup that is not in the document — axe calls that
		 `aria-required-attr`, critical. Empty it collapses to nothing. -->
	<div class={searched ? 'bg-popover mt-2 overflow-hidden rounded-lg border shadow-sm' : ''}>
		<Command.List class={searched ? 'max-h-64 overflow-y-auto' : ''}>
			<Command.Viewport class={searched ? 'p-1' : ''}>
				{#if searched}
					{#each candidates as candidate (`${candidate.osm_type}/${candidate.osm_id}`)}
						{@const parts = splitName(candidate.display_name)}
						<Command.Item
							value={`${candidate.osm_type}/${candidate.osm_id}`}
							keywords={[candidate.display_name]}
							onSelect={() => choose(candidate)}
							class="data-selected:bg-accent data-selected:text-accent-foreground hover:bg-accent/60 flex cursor-pointer items-center gap-3 rounded-md px-2 py-2 text-sm transition-colors"
						>
							<MapPin class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
							<span class="min-w-0 flex-1">
								<span class="block truncate font-medium">{parts.name}</span>
								{#if parts.context}
									<span class="text-muted-foreground block truncate text-xs">{parts.context}</span>
								{/if}
							</span>
							{#if candidate.place_type}
								<span
									class="bg-muted text-muted-foreground shrink-0 rounded-md px-2 py-0.5 text-xs font-medium capitalize"
								>
									{candidate.place_type}
								</span>
							{/if}
							{#if candidate.area_sqkm != null}
								<!-- Measured on the simplified search polygon: enough to tell a
									 municipality from the province of the same name, which is what
									 the row is for, so it is marked approximate. -->
								<!-- Fixed width so the badges above it line up: the areas span three
									 orders of magnitude, and letting the column reflow leaves the
									 badge edge ragged down the list. -->
								<span class="text-muted-foreground w-20 shrink-0 text-right text-xs tabular-nums">
									{m.region_search_area_approx({
										area: areaLabel(candidate.area_sqkm)
									})}
								</span>
							{/if}
						</Command.Item>
					{/each}
				{/if}
			</Command.Viewport>
		</Command.List>
		<!-- Outside the list, which IS the listbox: a message among the options is
			 announced as one. Two states, because "nothing matched" and "things
			 matched but none is an area" call for different advice. Rendered only once
			 a search has ANSWERED — `Command.Empty` keys off "no options mounted",
			 which is equally true mid-request and during an outage. -->
		{#if answered}
			<Command.Empty>
				{#if filteredOut > 0}
					{m.region_search_no_boundary()}
				{:else}
					{m.region_search_no_match()}
				{/if}
			</Command.Empty>
		{/if}
	</div>
</Command.Root>

<!-- The pill already carries `aria-live`; this one announces what the search
	 returned, named, so the sentence differs between two searches. -->
<p class="sr-only" role="status" aria-live="polite">{announcement}</p>
