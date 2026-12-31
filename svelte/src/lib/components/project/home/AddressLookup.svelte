<script lang="ts">
	// One street address, looked up on the reader's Enter (never as they type: the
	// public geocoder forbids it), and under it the walks from it, or why there are
	// none. The address lives in this component alone and only until it is cleared.
	import { ChevronDown, Info, Search, X } from '@lucide/svelte';
	import { tick } from 'svelte';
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

	/** The rows of an answer before the rest are asked for. */
	const AT_REST = 5;

	let {
		projectId,
		city,
		pin = $bindable(null),
		answered = $bindable(false),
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
		/** Every measure of every topic, in the Overview's order. */
		measures: Measure[];
		/** The slug of the measure on the map. */
		chosen: string | null;
		/** The card is beside the map's, not a phone's. */
		wide: boolean;
		onpick: (slug: string) => void;
	} = $props();

	let address = $state('');
	let pending = $state.raw<AbortController | null>(null);
	let result = $state.raw<AddressLookupResponse | null>(null);
	let problem = $state('');
	let all = $state(false);
	let details = $state(false);
	let field = $state<HTMLInputElement | null>(null);
	let heading = $state<HTMLElement | null>(null);
	let root = $state<HTMLElement | null>(null);

	const open = $derived(result !== null || problem !== '');
	/** The walks of the measures on the page, in its order. */
	const walks = $derived.by(() => {
		if (result?.status !== 'ok') return [];
		const { rows } = result;
		return measures.flatMap((of) => {
			const { source } = of.map;
			const row = 'access' in source && rows.find(({ key }) => key === source.access);
			return row ? [{ row, of }] : [];
		});
	});
	const shown = $derived(all ? walks : walks.slice(0, AT_REST));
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
				return result?.snap_m == null
					? ''
					: m.address_snap({ metres: formatNumber(Math.round(result.snap_m)) });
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
		all = false;
		details = false;
	}

	function forget(): void {
		clear();
		address = '';
	}

	// Another project, or no map to look at any more.
	$effect(() => {
		void projectId;
		return forget;
	});

	function close(): void {
		forget();
		field?.focus();
	}

	/** An address deleted by hand goes as with the button: no pin without its address. */
	function oninput(event: Event & { currentTarget: HTMLInputElement }): void {
		if (event.currentTarget.value === '') clear();
	}

	function onkeydown(event: KeyboardEvent): void {
		if (event.key !== 'Escape' || event.defaultPrevented || !(open || pending)) return;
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
		// The answer is read out, and a phone's keyboard leaves the map.
		await tick();
		heading?.focus();
	}
</script>

<svelte:window {onkeydown} />

<div
	bind:this={root}
	class="bg-card text-card-foreground has-[input:focus-visible]:border-ring has-[input:focus-visible]:ring-ring absolute inset-x-3 top-16.5 z-10 flex max-h-[calc(100%-5rem)] flex-col md:max-h-[calc(100%-13.5rem)] md:top-3 overflow-hidden rounded-[1.25rem] border shadow-sm has-[input:focus-visible]:ring-2 md:right-auto md:left-3.5 md:w-76 lg:w-82"
>
	<form role="search" onsubmit={submit} class="flex h-10 shrink-0 items-center pr-1 pl-4">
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
		{#if address || open || pending}
			<Button
				variant="ghost"
				size="icon-sm"
				class="rounded-full"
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
			class="rounded-full"
			aria-label={m.address_submit()}
			aria-disabled={pending !== null}
		>
			{#if pending}<Spinner role="presentation" aria-hidden="true" />{:else}<Search
					aria-hidden="true"
				/>{/if}
		</Button>
	</form>
	<p role="status" class="sr-only">{pending ? m.address_pending() : ''}</p>
	{#if open}
		<div
			bind:this={heading}
			tabindex="-1"
			data-testid="address-answer"
			class="min-h-0 overflow-y-auto overscroll-contain border-t text-sm outline-hidden"
		>
			{#if walks.length}
				<p class="line-clamp-1 border-b px-4 py-1.5 font-medium" title={result?.label}>
					{result?.label}
				</p>
				<ul>
					{#each shown as { row, of }, index (of.slug)}
						{#if all && of.heading && of.heading !== shown[index - 1]?.of.heading}
							<li
								role="presentation"
								class="text-muted-foreground border-t px-4 pt-2.5 pb-1 text-xs"
							>
								{of.heading}
							</li>
						{/if}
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
					{#if walks.length > AT_REST}
						<Button
							variant="ghost"
							size="sm"
							class={wide ? '' : 'h-11'}
							aria-expanded={all}
							onclick={() => (all = !all)}
						>
							<ChevronDown class={all ? 'rotate-180' : ''} aria-hidden="true" />
							{all ? m.address_fewer() : m.address_more({ count: walks.length - AT_REST })}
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
						{message && `${message}.`}
						{m.about_address()}
					</p>
				{/if}
			{:else}
				<div class="px-4 pt-1.5 pb-2.5">
					{#if result?.label}
						<p class="line-clamp-1 font-medium" title={result.label}>{result.label}</p>
					{/if}
					<p class="text-muted-foreground text-xs">{message}</p>
				</div>
			{/if}
		</div>
	{/if}
</div>
