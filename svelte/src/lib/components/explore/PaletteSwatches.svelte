<script lang="ts">
	// The inner colour-swatch strip shared by every palette renderer (Preferences
	// PaletteSelect, the Explore PaletteMenu trigger + menu rows, and the
	// GraduatedLegend). Each call site keeps its OWN container (grid vs flex, tokens vs
	// dark) — this component only renders the row of `<span>` swatches so the colours
	// and per-swatch markup stay in one place and can never drift.
	//
	// `layout`:
	//   'grid' (default) — bare `<span>` per colour; the container is a CSS grid whose
	//                      `grid-template-columns: repeat(n, …)` sizes them. Uses
	//                      `background:` shorthand and `aria-hidden` (decorative
	//                      picker swatches). This is the palette-picker idiom.
	//   'flex'           — each swatch is `flex-1` inside a flex container, coloured via
	//                      `background-color:`. This is the GraduatedLegend idiom.
	let {
		colors,
		layout = 'grid',
		keyPrefix = ''
	}: { colors: readonly string[]; layout?: 'grid' | 'flex'; keyPrefix?: string } = $props();
</script>

{#if layout === 'flex'}
	{#each colors as c, i (`${keyPrefix}${i}`)}
		<span class="flex-1" style={`background-color:${c}`}></span>
	{/each}
{:else}
	{#each colors as color, i (`${keyPrefix}${i}`)}
		<span style={`background:${color}`} aria-hidden="true"></span>
	{/each}
{/if}
