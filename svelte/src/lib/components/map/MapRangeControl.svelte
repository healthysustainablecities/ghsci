<script lang="ts">
	// A one-row map control for picking a distance: slider, the value, and a
	// readout whose explanation opens on hover (mouse) or tap. Generic: the
	// caller supplies every word.
	import type { Snippet } from 'svelte';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import MapControlBar from './MapControlBar.svelte';

	/** Snap reach on release: 1 min on foot. */
	const SNAP_M = 80;
	const DEBOUNCE_MS = 150;

	let {
		value = $bindable(),
		min,
		max,
		step,
		stops,
		format,
		readout,
		widestReadout = '',
		explanation,
		onCommit,
		ariaLabel,
		lead,
		class: className = ''
	}: {
		value: number;
		min: number;
		max: number;
		step: number;
		/** Snap dots, metres. */
		stops: number[];
		format: (v: number) => string;
		/** null while loading. */
		readout: string | null;
		/** The widest the readout can read (e.g. "100.0 %"): its room is kept so
		 *  the slider never resizes while the figure changes. */
		widestReadout?: string;
		/** One sentence; `<b>` is the only markup kept, everything else is escaped.
		 *  Empty or null: the readout is plain text. */
		explanation: string | null;
		onCommit: (v: number) => void;
		ariaLabel: string;
		/** What stands before the slider. */
		lead?: Snippet;
		/** Placement overrides, merged over the default top-centre spot. */
		class?: string;
	} = $props();

	const shownStops = $derived(stops.filter((s) => s >= min && s <= max));

	// Escape all of it, then let `<b>`/`</b>` back in: safe whatever the caller
	// interpolated into the sentence.
	const explanationHtml = $derived(
		explanation
			?.replaceAll('&', '&amp;')
			.replaceAll('<', '&lt;')
			.replaceAll('>', '&gt;')
			.replaceAll('"', '&quot;')
			.replaceAll('&lt;b&gt;', '<b>')
			.replaceAll('&lt;/b&gt;', '</b>')
	);

	// While the next figure is read (readout null), the last one stays, dimmed:
	// swapping it for a spinner and back made the control flicker as you dragged.
	let last: { readout: string; html: string | undefined } | null = null;
	const shown = $derived.by(() => {
		if (readout !== null) last = { readout, html: explanationHtml };
		return last;
	});
	const reading = $derived(readout === null);

	let dragging = false;
	let timer: ReturnType<typeof setTimeout> | undefined;
	/** The value the debounce already sent during the current drag, so the
	 *  release does not send it twice. Reset per drag: a value from an earlier
	 *  drag (or one the parent set since) must not swallow a commit. */
	let sentThisDrag: number | undefined;

	function commit(v: number) {
		clearTimeout(timer);
		onCommit(v);
	}

	function startDrag() {
		dragging = true;
		sentThisDrag = undefined;
	}

	function onValueChange(v: number) {
		// Keyboard steps commit on their own, through onValueCommit.
		if (!dragging) return;
		clearTimeout(timer);
		timer = setTimeout(() => {
			sentThisDrag = v;
			commit(v);
		}, DEBOUNCE_MS);
	}

	function onValueCommit(v: number) {
		if (dragging) {
			dragging = false;
			// Snap on pointer release only: a keyboard step next to a stop would
			// otherwise snap straight back and never get past it.
			v = shownStops.find((s) => Math.abs(s - v) <= SNAP_M) ?? v;
			value = v;
			if (v === sentThisDrag) return clearTimeout(timer);
		}
		commit(v);
	}

	$effect(() => () => clearTimeout(timer));
</script>

<!-- Window listeners run after bits-ui's document ones, so a normal release has
     already snapped and committed; this only clears a drag that ended without
     one (a cancelled touch), which would otherwise snap the next keyboard step. -->
<svelte:window onpointerup={() => (dragging = false)} onpointercancel={() => (dragging = false)} />

{#snippet sentence()}
	<!-- Escaped above; only <b> survives. -->
	<!-- eslint-disable-next-line svelte/no-at-html-tags -->
	<p class="text-muted-foreground [&_b]:text-foreground">{@html shown?.html}</p>
{/snippet}

<MapControlBar
	slotName="map-range-control"
	readout={shown?.readout ?? null}
	{reading}
	{widestReadout}
	details={shown?.html ? sentence : null}
	class={className}
>
	{@render lead?.()}
	<div class="relative flex min-w-12 flex-1 items-center" onpointerdowncapture={startDrag}>
		<!-- `exact`: the thumb sits on the dot of the distance it holds. -->
		<Slider
			bind:value
			{min}
			{max}
			{step}
			{ariaLabel}
			{onValueChange}
			{onValueCommit}
			thumbPositioning="exact"
		/>
		{#each shownStops as s (s)}
			<span
				data-stop={s}
				aria-hidden="true"
				class="bg-foreground/40 pointer-events-none absolute top-1/2 size-1 -translate-x-1/2 -translate-y-1/2 rounded-full"
				style:left="{((s - min) / (max - min)) * 100}%"
			></span>
		{/each}
	</div>
	<!-- Stacked in one cell with its narrowest and widest readings, drawn
		 invisibly by CSS (so no text or screen-reader output), so its width never
		 changes as the value does. -->
	<span class="inline-grid justify-items-end tabular-nums">
		<span
			data-sizer={format(min)}
			class="invisible [grid-area:1/1] before:content-[attr(data-sizer)]"
		></span>
		<span
			data-sizer={format(max)}
			class="invisible [grid-area:1/1] before:content-[attr(data-sizer)]"
		></span>
		<span class="[grid-area:1/1]">{format(value)}</span>
	</span>
</MapControlBar>
