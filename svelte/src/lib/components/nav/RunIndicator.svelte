<script lang="ts">
	// One in-flight-run pill, rendered IDENTICALLY as the top-bar global badge AND as
	// each page's running action button — so the progress indicator looks the same on
	// every route (no jarring style change when you navigate mid-run). It's the app's
	// primary Button so it sits naturally in the bar next to the other controls.
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Button, type ButtonProps } from '#lib/components/ui/button/index.js';

	let {
		label,
		done = 0,
		total = 0,
		...rest
	}: { label: string; done?: number; total?: number } & ButtonProps = $props();
</script>

<Button class="gap-1.5" {...rest}>
	<Spinner class="size-3.5" aria-hidden="true" />
	{label}…{#if total > 0}&nbsp;<span class="tabular-nums">{done}/{total}</span>{/if}
</Button>
