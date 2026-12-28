<script lang="ts">
	// A scale's colours as a strip, for the layer panel's symbol and the legend's bar.
	// The caller gives the flex container, and hides it from a screen reader.
	let { colors }: { colors: readonly string[] } = $props();
</script>

{#each colors as color, index (index)}
	<span class="flex-1" style:background={color}></span>
{/each}
