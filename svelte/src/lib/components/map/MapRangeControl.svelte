<script lang="ts">
	// A one-row map control for picking a distance: slider, the value, and a
	// readout whose explanation opens on hover (mouse) or tap. Generic: the
	// caller supplies every word.
	import { Slider } from '#lib/components/ui/slider/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { cn } from '#lib/utils.js';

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
		explanation,
		onCommit,
		ariaLabel,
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
		/** One sentence; `<b>` is the only markup kept, everything else is escaped.
		 *  Empty or null: the readout is plain text. */
		explanation: string | null;
		onCommit: (v: number) => void;
		ariaLabel: string;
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

<div
	data-slot="map-range-control"
	class={cn(
		'bg-card text-card-foreground absolute top-4 left-1/2 z-10 flex h-10 w-[26rem] -translate-x-1/2 items-center gap-3 rounded-full border px-4 text-sm whitespace-nowrap shadow-md max-sm:inset-x-2 max-sm:top-2 max-sm:w-auto max-sm:translate-x-0',
		className
	)}
>
	<div class="relative flex min-w-12 flex-1 items-center" onpointerdowncapture={startDrag}>
		<Slider bind:value {min} {max} {step} {ariaLabel} {onValueChange} {onValueCommit} />
		{#each shownStops as s (s)}
			<span
				data-stop={s}
				aria-hidden="true"
				class="bg-foreground/40 pointer-events-none absolute top-1/2 size-1 -translate-x-1/2 -translate-y-1/2 rounded-full"
				style:left="{((s - min) / (max - min)) * 100}%"
			></span>
		{/each}
	</div>
	<span class="tabular-nums">{format(value)}</span>
	<span class="border-l pl-3 tabular-nums">
		{#if readout === null}
			<Spinner class="text-muted-foreground" />
		{:else if explanationHtml}
			<Popover.Root>
				<Popover.Trigger
					type="button"
					openOnHover
					openDelay={0}
					class="focus-visible:ring-ring rounded font-medium underline decoration-dotted underline-offset-4 outline-hidden focus-visible:ring-2"
				>
					{readout}
				</Popover.Trigger>
				<Popover.Content sideOffset={8} class="w-72 p-3 text-sm leading-relaxed">
					<!-- Escaped above; only <b> survives. -->
					<!-- eslint-disable-next-line svelte/no-at-html-tags -->
					<p class="text-muted-foreground [&_b]:text-foreground">{@html explanationHtml}</p>
				</Popover.Content>
			</Popover.Root>
		{:else}
			<!-- Nothing to explain: plain text, not a button that opens nothing. -->
			<span class="font-medium">{readout}</span>
		{/if}
	</span>
</div>
