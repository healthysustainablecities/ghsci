<script module lang="ts">
	// Declared once, so that the chart is in place at once the next time.
	const loadChart = () => import('#lib/components/results/DistributionChart.svelte');
</script>

<script lang="ts">
	// How an access metric is read, over the map: within a walking distance (the slider,
	// and the city's share within it) or as that distance (how the residents are spread
	// over it, in the map's colours). A figure speaks only for the view chosen: while
	// that is still being read it waits.
	import { tick } from 'svelte';
	import { MediaQuery } from 'svelte/reactivity';
	import {
		ACCESS_STEP_M,
		MIN_THRESHOLD_M,
		type AccessController
	} from '#lib/analysis/accessController.svelte.js';
	import type { AccessAnswer, AccessMode } from '#lib/api/access.js';
	import {
		distributionBars,
		walkingBars,
		walkingScale,
		type ClassTally,
		type DistributionBar
	} from '#lib/choropleth/index.js';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import MapControlBar from '#lib/components/map/MapControlBar.svelte';
	import MapRangeControl from '#lib/components/map/MapRangeControl.svelte';
	import * as RadioGroup from '#lib/components/ui/radio-group/index.js';
	import * as msg from '#lib/paraglide/messages.js';
	import { cn, formatNumber } from '#lib/utils.js';

	let {
		access,
		mode,
		onMode,
		value,
		view,
		tally,
		class: className
	}: {
		access: AccessController;
		/** The view chosen, which the answer may still lag. */
		mode: AccessMode;
		onMode: (mode: AccessMode) => void;
		/** The distance the control holds; null until it is known. */
		value: number | null;
		/** What the figures are of: within a distance the latest answer's, by distance
		 *  that of the map on screen. */
		view: AccessAnswer['view'];
		/** The residents per bar of the walking map on screen; null while it is another. */
		tally: ClassTally | null;
		class?: string;
	} = $props();

	// Below it the bar has no room for the minutes beside the switch and the slider.
	const roomy = new MediaQuery('min-width: 64rem', true);

	const share = $derived(access.current?.view.groups[0]?.value);
	const percent = (figure: number) =>
		`${formatNumber(figure, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} %`;
	const metres = (distance: number) => `${formatNumber(distance)} m`;
	const minutes = (distance: number) => Math.round(distance / 80);

	const title = $derived(msg.access_chart_title({ destination: view.destination }));
	/** Undefined while it is read, null when there are no residents to count. */
	const bars = $derived(
		tally
			? distributionBars(walkingBars(view.horizon_m), tally, walkingScale(view.horizon_m))
			: undefined
	);

	let group = $state<HTMLElement | null>(null);
	/** The slider and the chart are two bars, so the switch is drawn anew: the focus goes
	 *  with it. */
	async function choose(next: AccessMode) {
		onMode(next);
		await tick();
		group?.querySelector<HTMLElement>('[aria-checked="true"]')?.focus();
	}

	// On a phone the switch has a line of its own at the top of the bar (`views`), and the
	// slider or the chart the whole width under it: a finger needs the longer track.
	const bar = $derived(
		cn(
			'gap-2 px-3 max-sm:h-18 max-sm:rounded-2xl max-sm:pt-7 max-sm:text-xs lg:w-[32rem] lg:gap-3 lg:px-4',
			className
		)
	);
</script>

{#snippet views()}
	<RadioGroup.Root
		bind:ref={group}
		value={mode}
		onValueChange={(next) => void choose(next as AccessMode)}
		orientation="horizontal"
		aria-label={msg.access_view_show()}
		class="flex gap-2.5 border-r pr-2 max-sm:absolute max-sm:top-0.5 max-sm:border-r-0 lg:pr-3"
	>
		{#each [{ value: 'within', label: msg.access_view_within() }, { value: 'distance', label: msg.access_view_distance() }] as option (option.value)}
			<RadioGroup.Item value={option.value}>
				{#snippet child({ props, checked })}
					<button
						{...props}
						class={[
							'focus-visible:ring-ring touch-area h-7 rounded underline-offset-4 outline-hidden focus-visible:ring-2',
							checked
								? 'text-foreground underline decoration-1'
								: 'text-muted-foreground hover:text-foreground'
						]}
					>
						{option.label}
					</button>
				{/snippet}
			</RadioGroup.Item>
		{/each}
	</RadioGroup.Root>
{/snippet}

{#snippet chart(bars: DistributionBar[], size: 'small' | 'full')}
	<DeferredComponent
		load={loadChart}
		props={{ bars, target: null, format: metres, label: title, size }}
		failureTitle={msg.distribution_load_failed()}
		failureClass="bg-card absolute inset-x-0 top-full mt-2 rounded-lg whitespace-normal shadow-md"
	>
		{#snippet pending()}{/snippet}
	</DeferredComponent>
{/snippet}

{#snippet details()}
	{#if bars}
		<p class="font-medium">{title}</p>
		<p class="text-muted-foreground mb-2">{msg.access_chart_note()}</p>
		{@render chart(bars, 'full')}
	{/if}
{/snippet}

{#if mode === 'within' && value !== null}
	<MapRangeControl
		lead={views}
		{value}
		min={MIN_THRESHOLD_M}
		max={view.horizon_m}
		step={ACCESS_STEP_M}
		stops={[400, 800, 1200, 1600, 2000]}
		format={(v) => (roomy.current ? `${metres(v)} · ${minutes(v)} min` : metres(v))}
		readout={share === undefined ? null : share === null ? '—' : percent(share)}
		widestReadout={percent(100)}
		explanation={share == null || view.published.scoring !== 'binary'
			? null
			: msg.access_threshold_explanation({
					share: `<b>${percent(share)}</b>`,
					distance: `<b>${metres(value)}</b>`,
					minutes: minutes(value),
					destination: view.destination
				})}
		onCommit={(v) => access.set(v)}
		class={bar}
		ariaLabel={msg.access_view_threshold({ distance: formatNumber(value) })}
	/>
{:else}
	<MapControlBar
		slotName="access-distance"
		readout={bars ? msg.access_chart_open() : access.failed || bars === null ? '—' : null}
		widestReadout={msg.access_chart_open()}
		details={bars ? details : null}
		detailsClass="w-96 max-w-[calc(100vw-2rem)]"
		class={bar}
	>
		{@render views()}
		<!-- On a phone, room for the half of the last limit that hangs over the chart's end. -->
		<div class="min-w-12 flex-1 max-sm:pr-2">
			{#if bars}{@render chart(bars, 'small')}{/if}
		</div>
	</MapControlBar>
{/if}
