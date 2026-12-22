<script lang="ts">
	// Test-only wrapper: holds the pin and the walks the page would show, and can take the
	// lookup away with its map. Not a route.
	import type { ComponentProps } from 'svelte';
	import AddressLookup from './AddressLookup.svelte';

	let {
		shown = true,
		...props
	}: Omit<ComponentProps<typeof AddressLookup>, 'pin' | 'walks'> & { shown?: boolean } = $props();
	let pin = $state<{ lon: number; lat: number } | null>(null);
	let walks = $state<ComponentProps<typeof AddressLookup>['walks']>(null);
</script>

<div class="relative">
	<!-- The map, which the field stands over. -->
	<div class="h-40"></div>
	{#if shown}<AddressLookup {...props} bind:pin bind:walks />{/if}
</div>
<output data-testid="pin">{pin ? `${pin.lon},${pin.lat}` : ''}</output>
<output data-testid="walks">{walks?.length ?? 0}</output>
