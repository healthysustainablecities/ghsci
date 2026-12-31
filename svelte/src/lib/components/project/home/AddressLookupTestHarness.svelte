<script lang="ts">
	// Test-only wrapper: holds the pin and the chosen measure as the page would, and can take
	// the lookup away with its map. Not a route.
	import type { ComponentProps } from 'svelte';
	import AddressLookup from './AddressLookup.svelte';

	let {
		shown = true,
		onpick,
		...props
	}: Omit<ComponentProps<typeof AddressLookup>, 'pin' | 'answered' | 'chosen' | 'onpick'> & {
		shown?: boolean;
		onpick?: (slug: string) => void;
	} = $props();
	let pin = $state<{ lon: number; lat: number } | null>(null);
	let chosen = $state<string | null>(null);
	let answered = $state(false);

	function pick(slug: string): void {
		chosen = slug;
		onpick?.(slug);
	}
</script>

<div class="relative">
	<!-- The map, which the field stands over. -->
	<div class="h-160"></div>
	{#if shown}
		<AddressLookup {...props} {chosen} onpick={pick} bind:pin bind:answered />
	{/if}
</div>
<output data-testid="pin">{pin ? `${pin.lon},${pin.lat}` : ''}</output>
<output data-testid="answered">{answered}</output>
