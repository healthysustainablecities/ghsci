<script lang="ts">
	// One street address, looked up on the reader's Enter (never as they type: the
	// public geocoder forbids it), and under it where it was found or why it was not.
	// The walks from it go to the page's figures. The address lives in this component
	// alone and only until it is cleared.
	import { Search, X } from '@lucide/svelte';
	import { tick } from 'svelte';
	import { lookupAddress, type AddressLookupResponse } from '#lib/api/addressLookup.js';
	import { problemOf, statusOf } from '#lib/api/submit.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatNumber } from '#lib/utils.js';

	let {
		projectId,
		city,
		pin = $bindable(null),
		walks = $bindable(null)
	}: {
		projectId: string;
		city: string;
		/** Where the address is, for the map. */
		pin?: { lon: number; lat: number } | null;
		/** The walks from it, for the figures; null without an address in the city. */
		walks?: AddressLookupResponse['rows'] | null;
	} = $props();

	let address = $state('');
	let pending = $state.raw<AbortController | null>(null);
	let result = $state.raw<AddressLookupResponse | null>(null);
	let problem = $state('');
	let field = $state<HTMLInputElement | null>(null);
	let heading = $state<HTMLElement | null>(null);
	let root = $state<HTMLElement | null>(null);

	const open = $derived(result !== null || problem !== '');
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
		walks = null;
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
			walks = found.status === 'ok' ? found.rows : null;
		} catch (error) {
			if (mine.signal.aborted) return;
			problem = reason(error);
		}
		pending = null;
		// The answer is read out, and a phone's keyboard leaves the map.
		await tick();
		heading?.focus();
	}
</script>

<svelte:window {onkeydown} />

<div
	bind:this={root}
	class="bg-card text-card-foreground has-[input:focus-visible]:border-ring has-[input:focus-visible]:ring-ring absolute inset-x-3 top-16.5 z-10 md:top-3 overflow-hidden rounded-[1.25rem] border shadow-sm has-[input:focus-visible]:ring-2 md:right-auto md:left-3.5 md:w-76 lg:w-82"
>
	<form role="search" onsubmit={submit} class="flex h-10 items-center pr-1 pl-4">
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
			class="border-t px-4 pt-1.5 pb-2.5 text-sm outline-hidden"
		>
			{#if result?.label}
				<p class="line-clamp-1 font-medium md:line-clamp-2" title={result.label}>{result.label}</p>
			{/if}
			<p class="text-muted-foreground text-xs">{message}</p>
		</div>
	{/if}
</div>
