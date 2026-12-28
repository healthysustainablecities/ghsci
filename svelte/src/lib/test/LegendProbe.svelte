<script lang="ts">
	// The real legend, and beside it the counts it is given per class: under a share it
	// writes none of them.
	import type { ComponentProps } from 'svelte';
	import GraduatedLegendImplementation from '#lib/components/layers/GraduatedLegendImplementation.svelte';

	let props: ComponentProps<typeof GraduatedLegendImplementation> = $props();
</script>

<GraduatedLegendImplementation {...props} />
<span class="sr-only" data-testid="legend-counts">{props.classes?.cells.join()}</span>
