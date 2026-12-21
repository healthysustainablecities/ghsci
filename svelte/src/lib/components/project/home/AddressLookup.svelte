<script lang="ts">
	// One street address, looked up on the reader's Enter (never as they type: the
	// public geocoder forbids it), and the card with its answer. The address lives in
	// this component alone and only until its card is closed.
	import { Search, X } from '@lucide/svelte';
	import type { Geometry } from 'geojson';
	import { tick } from 'svelte';
	import { lookupAddress, type AddressLookupResponse } from '#lib/api/addressLookup.js';
	import { problemOf, statusOf } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import AddressCard from './AddressCard.svelte';
	import { cardSide } from './profile.js';

	let {
		projectId,
		city,
		region,
		pin = $bindable(null)
	}: {
		projectId: string;
		city: string;
		/** What the map frames: it tells which half of the map the pin is in. */
		region: Geometry | null;
		/** Where the address is, for the map. */
		pin?: { lon: number; lat: number } | null;
	} = $props();

	let address = $state('');
	let pending = $state<AbortController | null>(null);
	let result = $state<AddressLookupResponse | null>(null);
	let problem = $state('');
	let field = $state<HTMLInputElement | null>(null);
	let heading = $state<HTMLElement | null>(null);
	let root = $state<HTMLElement | null>(null);

	const open = $derived(result !== null || problem !== '');
	// The map is centred on the region, so the card stands in the other half.
	const side = $derived(cardSide(region, pin));

	/** The card and its pin go, and an answer still on its way is no longer wanted. */
	function clear(): void {
		pending?.abort();
		pending = null;
		result = null;
		problem = '';
		pin = null;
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
		// The answer is read out, and on a phone brought into view.
		await tick();
		heading?.focus();
	}
</script>

<svelte:window {onkeydown} />

<div bind:this={root}>
	<form
		role="search"
		onsubmit={submit}
		class="bg-card text-card-foreground focus-within:border-ring focus-within:ring-ring absolute inset-x-3 top-3 flex h-10 items-center rounded-full border pr-1 pl-4 shadow-sm focus-within:ring-2 lg:right-auto lg:left-4 lg:w-88 lg:max-w-[calc(100%-2rem)]"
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
		<AddressCard
			{result}
			{problem}
			{city}
			onclose={close}
			bind:heading
			data-side={side}
			class="border-t lg:absolute lg:top-16 lg:max-h-[calc(100%-5.5rem)] lg:w-[clamp(18rem,calc(50%-1.5rem),22rem)] lg:overflow-y-auto lg:rounded-xl lg:border lg:shadow-lg data-[side=left]:lg:left-4 data-[side=right]:lg:right-4"
		/>
	{/if}
</div>
