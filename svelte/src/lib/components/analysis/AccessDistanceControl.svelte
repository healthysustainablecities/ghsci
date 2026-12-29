<script module lang="ts">
	import * as msg from '#lib/paraglide/messages.js';
	import { formatNumber } from '#lib/utils.js';

	/** The headline figure as a sentence: in the control's details, and on a phone in the
	 *  legend. `mark` wraps the two figures. */
	export const accessSentence = (
		share: string,
		distance: number,
		destination: string,
		mark = (figure: string) => figure
	) =>
		msg.access_threshold_explanation({
			share: mark(share),
			distance: mark(`${formatNumber(distance)} m`),
			minutes: walkMinutes(distance),
			destination
		});
	const walkMinutes = (distance: number) => Math.round(distance / 80);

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
	import { headlinePercent } from '#lib/components/layers/shareText.js';
	import MapControlBar from '#lib/components/map/MapControlBar.svelte';
	import MapRangeControl from '#lib/components/map/MapRangeControl.svelte';
	import * as RadioGroup from '#lib/components/ui/radio-group/index.js';
	import { cn } from '#lib/utils.js';

	let {
		access,
		mode,
		onMode,
		view,
		tally,
		figureInLegend = false,
		class: className
	}: {
		access: AccessController;
		/** The view chosen, which the answer may still lag. */
		mode: AccessMode;
		onMode: (mode: AccessMode) => void;
		/** What the figures are of: within a distance the latest answer's, by distance
		 *  that of the map on screen. */
		view: AccessAnswer['view'];
		/** The residents per bar of the walking map on screen; null while it is another. */
		tally: ClassTally | null;
		/** The legend says the figure wherever the phone layout applies. */
		figureInLegend?: boolean;
		class?: string;
	} = $props();

	const value = $derived(access.value);

	// Below it the bar has no room for the minutes beside the switch and the slider.
	const roomy = new MediaQuery('min-width: 64rem', true);

	const share = $derived(access.current?.view.groups[0]?.value);
	const metres = (distance: number) => `${formatNumber(distance)} m`;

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

	// On a phone the switch and the readout have a line of their own at the top of the
	// bar, and the slider or the chart the whole width under it: a finger needs the
	// longer track, and 44 px to land on.
	const bar = $derived(
		cn(
			'gap-2 px-3 phone:h-22 phone:rounded-2xl phone:pt-10 max-sm:text-xs lg:w-[32rem] lg:gap-3 lg:px-4',
			'phone:[&>:last-child]:absolute phone:[&>:last-child]:top-2 phone:[&>:last-child]:right-3 phone:[&>:last-child]:border-l-0',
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
		class="phone:absolute phone:top-1 phone:left-3 phone:gap-3 phone:border-r-0 flex gap-2.5 border-r pr-2 lg:pr-3"
	>
		{#each [{ value: 'within', label: msg.access_view_within() }, { value: 'distance', label: msg.access_view_distance() }] as option (option.value)}
			<RadioGroup.Item value={option.value}>
				{#snippet child({ props, checked })}
					<button
						{...props}
						class={[
							'focus-visible:ring-ring touch-area h-7 rounded underline-offset-4 pointer-coarse:min-w-9 outline-hidden focus-visible:ring-2',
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
		format={(v) => (roomy.current ? `${metres(v)} · ${walkMinutes(v)} min` : metres(v))}
		readout={share === undefined ? null : share === null ? '—' : headlinePercent(share)}
		widestReadout={headlinePercent(100)}
		explanation={share == null
			? null
			: accessSentence(
					headlinePercent(share),
					value,
					view.destination,
					(figure) => `<b>${figure}</b>`
				)}
		onCommit={(v) => access.set(v)}
		class={cn(
			bar,
			'phone:gap-0.5 phone:pr-2 phone:pl-1',
			figureInLegend && 'phone:[&>:last-child]:hidden'
		)}
		ariaLabel={msg.access_view_threshold({ distance: formatNumber(value) })}
		lessLabel={msg.access_step_less({ metres: formatNumber(ACCESS_STEP_M) })}
		moreLabel={msg.access_step_more({ metres: formatNumber(ACCESS_STEP_M) })}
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
		<div class="phone:pr-2 min-w-12 flex-1">
			{#if bars}{@render chart(bars, 'small')}{/if}
		</div>
	</MapControlBar>
{/if}
