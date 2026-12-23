<script lang="ts">
	// The walking distance an access metric is read at, over the map: the slider, and
	// the city's share within it. The share speaks only for the distance the control
	// holds: while that is still being read it waits.
	import {
		ACCESS_STEP_M,
		MIN_THRESHOLD_M,
		type AccessController
	} from '#lib/analysis/accessController.svelte.js';
	import type { AccessAnswer } from '#lib/api/access.js';
	import MapRangeControl from '#lib/components/map/MapRangeControl.svelte';
	import * as msg from '#lib/paraglide/messages.js';
	import { formatNumber } from '#lib/utils.js';

	let {
		access,
		value,
		view,
		class: className
	}: {
		access: AccessController;
		/** The distance the control holds. */
		value: number;
		view: AccessAnswer['view'];
		class?: string;
	} = $props();

	const share = $derived(access.current?.view.groups[0]?.value);
	const percent = (figure: number) =>
		`${formatNumber(figure, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} %`;
	const metres = (distance: number) => `${formatNumber(distance)} m`;
	const minutes = (distance: number) => Math.round(distance / 80);
</script>

<MapRangeControl
	{value}
	min={MIN_THRESHOLD_M}
	max={view.horizon_m}
	step={ACCESS_STEP_M}
	stops={[400, 800, 1200, 1600, 2000]}
	format={(v) => `${metres(v)} · ${minutes(v)} min`}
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
	class={className}
	ariaLabel={msg.access_view_threshold({ distance: formatNumber(value) })}
/>
