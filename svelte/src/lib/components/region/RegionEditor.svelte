<script lang="ts">
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import PlaceSearch, { type PlaceCandidate } from './PlaceSearch.svelte';
	import RegionMethods from './RegionMethods.svelte';
	import type { RegionInput } from '#lib/api/queries.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { DEFAULT_REGION_BUFFER_M } from '#lib/stores/project/defaults.js';
	import { placeRegion } from '#lib/region/place.js';
	import { regionPreviewable } from '#lib/region/previewable.js';
	import { formatNumber } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';

	// Layout only. Every child hands a finished region up to the page, which owns
	// the one function that applies one — there is no draft state in between, and
	// so nothing to lose by navigating away.
	let {
		region = null,
		busy = false,
		searchValue = $bindable(''),
		onregion
	}: {
		region?: RegionInput | null;
		busy?: boolean;
		searchValue?: string;
		onregion: (region: RegionInput) => void | Promise<unknown>;
	} = $props();

	const BUFFER_MAX = 5000;
	const BUFFER_STEP = 100;

	// The place name already applied, so the search field can tell a name it is
	// merely displaying from one the user typed.
	const applied = $derived(region?.kind === 'place' ? (region.query ?? '') : '');

	// A buffer widens something. `ProjectDraftConfig.region` is never absent — a
	// new project is seeded with a bare `{kind:'place'}` — so `region != null` is
	// not the question; "is there a boundary to widen" is. Without this the buffer
	// controls are live on a fresh project and moving either one applies that bare
	// region, which resolves an empty query and errors.
	const hasBoundary = $derived(regionPreviewable(region));

	// One-way from the store plus a commit callback: a mirror would have to be
	// re-seeded on every external change, which is the bug the old editor's
	// `untrack` guard existed to paper over.
	const bufferM = $derived(region?.buffer_m ?? DEFAULT_REGION_BUFFER_M);

	// bits-ui fires `onValueCommit` on every arrow-key press, not only on pointer
	// release, so a held key would be one apply — one POST, one toast, one
	// freshness invalidation — per repeat. Short enough to feel instant on a
	// release, long enough to collapse a key-repeat run into the value the user
	// stopped on.
	const COMMIT_MS = 150;

	// TWO drafts, not one. The slider's `step` is 100, so feeding a half-typed
	// "1234" into it makes bits-ui snap to 1200 and fire `onValueChange` back —
	// rewriting the digits under the cursor. The typed text therefore never
	// reaches the slider, and the slider's live position never reaches the text
	// field while it is being edited.
	let sliderDraft = $state<number | null>(null);
	let typedBuffer = $state<string | null>(null);
	const sliderValue = $derived(sliderDraft ?? bufferM);
	const inputValue = $derived(typedBuffer ?? String(sliderValue));

	// A draft is held until the apply SETTLES. Clearing it at commit time snaps
	// the control back to the old number for the whole round trip, which reads as
	// a rejected edit. `busy` falling is the settle signal: either the store now
	// holds the new value, or the apply failed and the old one is the truth.
	let wasBusy = false;
	$effect(() => {
		if (wasBusy && !busy) {
			sliderDraft = null;
			typedBuffer = null;
		}
		wasBusy = busy;
	});

	let commitTimer: ReturnType<typeof setTimeout> | undefined;
	// The value waiting for the delay, with the region it was chosen for.
	let queued: { region: RegionInput | null; next: number; from: number } | null = null;
	// Leaving the page inside the delay commits the value instead of dropping it.
	$effect(() => {
		const forget = projectStore.holdBack(flushBuffer);
		return () => {
			forget();
			void flushBuffer();
		};
	});

	function flushBuffer(): void | Promise<unknown> {
		clearTimeout(commitTimer);
		const pending = queued;
		queued = null;
		if (!pending) return;
		if (!pending.region || pending.next === pending.from) {
			// Nothing will be applied, so nothing will settle — release the draft
			// here or the control would show it until the next apply.
			sliderDraft = null;
			typedBuffer = null;
			return;
		}
		return onregion({ ...pending.region, buffer_m: pending.next });
	}

	function applyBuffer(next: number): void {
		sliderDraft = next;
		queued = { region, next, from: bufferM };
		clearTimeout(commitTimer);
		commitTimer = setTimeout(flushBuffer, COMMIT_MS);
	}

	function onBufferInput(event: Event): void {
		typedBuffer = (event.currentTarget as HTMLInputElement).value;
	}

	/** Typing is not a choice; leaving the field or pressing Enter is. */
	function commitBufferInput(): void {
		const next = Number(typedBuffer);
		if (typedBuffer === null || typedBuffer.trim() === '' || !Number.isFinite(next) || next < 0) {
			typedBuffer = null;
			return;
		}
		// A typed number is decided when the field is left: no delay, so the click
		// that took the focus away (a link, Run analysis) cannot outrun it.
		applyBuffer(next);
		flushBuffer();
	}

	function onCandidate(candidate: PlaceCandidate): void {
		onregion(placeRegion(candidate, bufferM));
	}
</script>

<div class="space-y-5">
	<div class="space-y-1.5">
		<Label for="region-search">{m.region_search_label()}</Label>
		<PlaceSearch id="region-search" bind:value={searchValue} {applied} onselect={onCandidate} />
	</div>

	<RegionMethods {region} {busy} {onregion} />

	<div class="space-y-1.5">
		<Label for="region-buffer">{m.region_buffer_label()}</Label>
		<div class="flex items-center gap-3">
			<Slider
				value={sliderValue}
				min={0}
				max={BUFFER_MAX}
				step={BUFFER_STEP}
				disabled={busy || !hasBoundary}
				onValueChange={(next) => (sliderDraft = next)}
				onValueCommit={applyBuffer}
				ariaLabel={m.region_buffer_label()}
				class="flex-1"
			/>
			<Input
				id="region-buffer"
				type="number"
				min="0"
				step={BUFFER_STEP}
				class="w-24"
				value={inputValue}
				disabled={busy || !hasBoundary}
				oninput={onBufferInput}
				onblur={commitBufferInput}
				onkeydown={(event) => {
					if (event.key === 'Enter') commitBufferInput();
				}}
			/>
			<span class="text-muted-foreground w-8 shrink-0 text-xs">m</span>
		</div>
		<p class="text-muted-foreground text-xs">{m.region_buffer_hint()}</p>
		<p class="sr-only" aria-live="polite">
			{formatNumber(sliderValue, { maximumFractionDigits: 0 })}
		</p>
	</div>
</div>
