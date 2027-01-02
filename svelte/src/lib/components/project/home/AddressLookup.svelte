<script lang="ts">
	// One street address, looked up on the reader's Enter (never as they type: the
	// public geocoder forbids it), and under it the walks from it, or why there are
	// none. The address lives in this component alone and only until it is cleared.
	import { ChevronDown, Info, MapPin, Search, X } from '@lucide/svelte';
	import { flushSync, tick } from 'svelte';
	import { lookupAddress, type AddressLookupResponse } from '#lib/api/addressLookup.js';
	import { problemOf, statusOf } from '#lib/api/submit.js';
	import { exactDistance } from '#lib/choropleth/index.js';
	import { CHOSEN } from '#lib/components/indicators/listStyles.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn, formatNumber } from '#lib/utils.js';
	import { minutes } from './profile.js';
	import type { Measure } from './topics.js';

	let {
		projectId,
		city,
		pin = $bindable(null),
		answered = $bindable(false),
		searching = $bindable(false),
		sheetHeight = $bindable(0),
		all = $bindable(false),
		measures,
		chosen,
		wide,
		onpick
	}: {
		projectId: string;
		city: string;
		/** Where the address is, for the map. */
		pin?: { lon: number; lat: number } | null;
		/** An answer, or why there is none, is on screen. */
		answered?: boolean;
		/** The field is open on a phone, or a lookup is on its way. */
		searching?: boolean;
		/** What a phone's answer takes of the foot of the map, in px, while there is one. */
		sheetHeight?: number;
		/** Every walk is listed, not only the first few. */
		all?: boolean;
		/** Every measure of every topic, in the Overview's order. */
		measures: Measure[];
		/** The slug of the measure on the map. */
		chosen: string | null;
		/** One card over the map's corner. Else a phone's: a button, then the field over the
		 *  top row, then the address there and its walks in a sheet, which is not modal. */
		wide: boolean;
		onpick: (slug: string) => void;
	} = $props();

	let address = $state('');
	let pending = $state.raw<AbortController | null>(null);
	let result = $state.raw<AddressLookupResponse | null>(null);
	let problem = $state('');
	let details = $state(false);
	let field = $state<HTMLInputElement | null>(null);
	let heading = $state<HTMLElement | null>(null);
	let root = $state<HTMLElement | null>(null);
	let opener = $state<HTMLElement | null>(null);

	const open = $derived(result !== null || problem !== '');
	/** The rows of an answer before the rest are asked for: fewer over a phone's map. */
	const atRest = $derived(wide ? 5 : 3);
	/** The walks of the measures on the page, the shortest first, those out of reach last;
	 *  equal walks in the page's order. */
	const walks = $derived.by(() => {
		if (result?.status !== 'ok') return [];
		const { rows } = result;
		return (
			measures
				.flatMap((of) => {
					const { source } = of.map;
					const row = 'access' in source && rows.find(({ key }) => key === source.access);
					return row ? [{ row, of }] : [];
				})
				// Two out of reach: NaN, so 0.
				.sort((a, b) => (a.row.distance_m ?? Infinity) - (b.row.distance_m ?? Infinity) || 0)
		);
	});
	const shown = $derived(all ? walks : walks.slice(0, atRest));
	const metres = $derived(result?.snap_m == null ? null : formatNumber(Math.round(result.snap_m)));
	const message = $derived.by(() => {
		if (problem) return problem;
		switch (result?.status) {
			case 'outside':
				return m.address_outside({ city });
			case 'no_street_point':
				return m.address_no_street_point();
			case 'not_found':
				return m.address_not_found();
			default:
				return metres === null ? '' : m.address_snap({ metres });
		}
	});

	/** The answer and its pin go, and an answer still on its way is no longer wanted. */
	function clear(): void {
		pending?.abort();
		pending = null;
		result = null;
		problem = '';
		pin = null;
		answered = false;
		// A sheet that is gone takes no room: the next one says its own height.
		sheetHeight = 0;
		all = false;
		details = false;
	}

	function forget(): void {
		clear();
		address = '';
		searching = false;
	}

	// Another project, or no map to look at any more.
	$effect(() => {
		void projectId;
		return forget;
	});

	function close(): void {
		flushSync(forget);
		(wide ? field : opener)?.focus();
	}

	/** On a phone: the field, with the address to change. Focused within the tap, without
	 *  which iOS keeps its keyboard down. */
	function search(): void {
		flushSync(() => {
			// Why there was no answer goes; walks stay until the next ones are asked for.
			if (!walks.length) clear();
			searching = true;
		});
		field?.focus();
	}

	/** An address deleted by hand goes as with the button: no pin without its address. */
	function oninput(event: Event & { currentTarget: HTMLInputElement }): void {
		if (event.currentTarget.value !== '') return;
		clear();
		// A lookup given up in the card: no field is open on a phone, should it become one.
		if (wide) searching = false;
	}

	function onkeydown(event: KeyboardEvent): void {
		if (event.key !== 'Escape' || event.defaultPrevented || !(open || searching)) return;
		// Not the Escape of a dialog or a menu elsewhere on the page.
		const at = document.activeElement;
		if (at === document.body || root?.contains(at)) close();
	}

	/** Why a lookup failed, never in the server's words. */
	function reason(error: unknown): string {
		const code = problemOf(error)?.code;
		if (code === 'pipeline_running') return m.address_busy();
		if (code === 'precondition_failed') return m.address_no_results();
		if (code === 'geocoder_unavailable') return m.address_service_down();
		const status = statusOf(error);
		if (status === 429) return m.address_rate_limited();
		return status === undefined ? m.address_offline() : m.address_failed();
	}

	async function submit(event: SubmitEvent): Promise<void> {
		event.preventDefault();
		const asked = address.trim();
		if (!asked || pending) return;
		clear();
		const mine = new AbortController();
		pending = mine;
		searching = true;
		try {
			const found = await lookupAddress(projectId, asked, mine.signal);
			if (mine.signal.aborted) return;
			result = found;
			pin = found.lon != null && found.lat != null ? { lon: found.lon, lat: found.lat } : null;
		} catch (error) {
			if (mine.signal.aborted) return;
			problem = reason(error);
		}
		pending = null;
		answered = true;
		searching = false;
		// The answer is read out, and a phone's keyboard leaves the map.
		await tick();
		const first = wide ? null : heading?.querySelector<HTMLElement>('li button');
		// The sheet is still on its way up: the page must not scroll to it.
		(first ?? heading)?.focus({ preventScroll: true });
	}
</script>

<svelte:window {onkeydown} />

{#snippet form()}
	<form
		role="search"
		onsubmit={submit}
		class={['flex shrink-0 items-center pr-1 pl-4', wide ? 'h-10' : 'h-11.5']}
	>
		<label for="address-lookup" class="sr-only">{m.address_label()}</label>
		<input
			bind:this={field}
			bind:value={address}
			{oninput}
			id="address-lookup"
			type="text"
			enterkeyhint="search"
			autocomplete="off"
			autocorrect="off"
			spellcheck="false"
			maxlength="200"
			placeholder={m.address_placeholder({ city })}
			class="placeholder:text-muted-foreground h-full min-w-0 flex-1 truncate bg-transparent text-base outline-hidden md:text-sm"
		/>
		{#if !wide || address || open || pending}
			<Button
				variant="ghost"
				size="icon-sm"
				class={['rounded-full', !wide && 'size-11']}
				aria-label={m.address_clear()}
				onclick={close}
			>
				<X aria-hidden="true" />
			</Button>
		{/if}
		<Button
			type="submit"
			variant="ghost"
			size="icon"
			class={['rounded-full', !wide && 'size-11']}
			aria-label={m.address_submit()}
			aria-disabled={pending !== null}
		>
			{#if pending}<Spinner role="presentation" aria-hidden="true" />{:else}<Search
					aria-hidden="true"
				/>{/if}
		</Button>
	</form>
{/snippet}

{#snippet answer()}
	<div
		bind:this={heading}
		tabindex="-1"
		data-testid="address-answer"
		class="min-h-0 overflow-y-auto overscroll-contain text-sm outline-hidden"
	>
		{#if walks.length}
			{#if wide}
				<!-- Its padding is the box's: in the line's own, the second line shows. -->
				<div class="border-b px-4 py-1.5">
					<p class="line-clamp-1 font-medium" title={result?.label}>{result?.label}</p>
				</div>
			{/if}
			<ul>
				{#each shown as { row, of } (of.slug)}
					<li class="border-t first:border-t-0">
						<button
							type="button"
							aria-pressed={of.slug === chosen}
							class={cn(
								'hover:bg-accent focus-visible:ring-ring flex w-full items-center gap-2.5 px-4 py-1 text-left outline-hidden focus-visible:ring-2 focus-visible:ring-inset',
								wide ? 'min-h-9' : 'min-h-11',
								of.slug === chosen && CHOSEN
							)}
							onclick={() => onpick(of.slug)}
						>
							<of.icon class="text-muted-foreground size-4.5 shrink-0" aria-hidden="true" />
							<span class="min-w-0 flex-1 leading-tight">{of.name}</span>
							<span
								class={[
									'whitespace-nowrap tabular-nums',
									row.distance_m == null ? 'text-muted-foreground' : 'font-medium'
								]}
							>
								{row.distance_m == null
									? m.address_beyond({ distance: exactDistance(row.horizon_m) })
									: minutes(row.distance_m)}
							</span>
						</button>
					</li>
				{/each}
			</ul>
			<div class="flex items-center justify-between gap-2 border-t px-1.5">
				{#if walks.length > atRest}
					<Button
						variant="ghost"
						size="sm"
						class={wide ? '' : 'h-11'}
						aria-expanded={all}
						onclick={() => (all = !all)}
					>
						<ChevronDown class={all ? 'rotate-180' : ''} aria-hidden="true" />
						{all ? m.address_fewer() : m.address_more({ count: walks.length - atRest })}
					</Button>
				{/if}
				<Button
					variant="ghost"
					size="sm"
					class={['text-muted-foreground ml-auto', !wide && 'h-11']}
					aria-expanded={details}
					onclick={() => (details = !details)}
				>
					<Info aria-hidden="true" />
					{m.address_details()}
				</Button>
			</div>
			{#if details}
				<p class="text-muted-foreground border-t px-4 py-2 text-xs">
					{metres === null ? '' : m.address_snap_sentence({ metres })}
					{m.about_address()}
				</p>
			{/if}
		{:else}
			<div class={['px-4 pt-1.5 pb-2.5', !wide && 'flex items-center gap-3']}>
				{#if wide && result?.label}
					<p class="line-clamp-1 font-medium" title={result.label}>{result.label}</p>
				{/if}
				<p class="text-muted-foreground min-w-0 flex-1 text-xs">{message}</p>
				{#if !wide && result?.status !== 'ok'}
					<Button variant="outline" class="h-11" onclick={search}>
						{m.address_search_again()}
					</Button>
				{/if}
			</div>
		{/if}
	</div>
{/snippet}

<p role="status" class="sr-only">{pending ? m.address_pending() : ''}</p>
{#if wide}
	<div
		bind:this={root}
		class="bg-card text-card-foreground has-[input:focus-visible]:border-ring has-[input:focus-visible]:ring-ring absolute top-3 left-3.5 z-10 flex max-h-[calc(100%-13.5rem)] w-76 flex-col overflow-hidden rounded-[1.25rem] border shadow-sm has-[input:focus-visible]:ring-2 lg:w-82"
	>
		{@render form()}
		{#if open}
			<div class="flex min-h-0 flex-col border-t">{@render answer()}</div>
		{/if}
	</div>
{:else}
	<div bind:this={root}>
		{#if searching}
			<div
				class="bg-card text-card-foreground has-[input:focus-visible]:border-ring has-[input:focus-visible]:ring-ring absolute inset-x-3 top-3 z-30 rounded-xl border shadow-md has-[input:focus-visible]:ring-2"
			>
				{@render form()}
			</div>
		{:else if open}
			<div
				class="bg-card text-card-foreground absolute inset-x-3 top-3 z-30 flex h-11.5 items-center rounded-xl border pr-1 shadow-md"
			>
				<button
					type="button"
					aria-label={m.address_change({ address: result?.label || address })}
					class="focus-visible:ring-ring flex h-full min-w-0 flex-1 items-center gap-2.5 rounded-xl px-3.5 text-left text-sm font-medium outline-hidden focus-visible:ring-2"
					onclick={search}
				>
					<MapPin class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
					<span class="min-w-0 flex-1 truncate">{result?.label || address}</span>
				</button>
				<Button
					variant="ghost"
					size="icon"
					class="size-11 rounded-full"
					aria-label={m.address_clear()}
					onclick={close}
				>
					<X aria-hidden="true" />
				</Button>
			</div>
		{:else}
			<!-- A square: the page's own bar, beside it, has the figure on the map to say. -->
			<Button
				bind:ref={opener}
				variant="outline"
				size="icon"
				class="bg-card dark:bg-card absolute top-3 right-3 z-20 size-11.5 rounded-xl shadow-md"
				aria-label={m.address_search()}
				onclick={search}
			>
				<Search aria-hidden="true" />
			</Button>
		{/if}
		{#if open}
			<section
				bind:clientHeight={sheetHeight}
				aria-label={result?.label || address}
				class="bg-card text-card-foreground animate-in slide-in-from-bottom absolute inset-x-0 bottom-0 z-20 flex max-h-3/5 flex-col rounded-t-2xl border-t pt-2 pb-[env(safe-area-inset-bottom)] shadow-xl"
			>
				<span class="bg-border mx-auto mb-1 h-1.5 w-9 shrink-0 rounded-full" aria-hidden="true"
				></span>
				{@render answer()}
			</section>
		{/if}
	</div>
{/if}
