<script lang="ts">
	// The legend of a walking map: its bands in minutes.
	import ClassLegend from './ClassLegend.svelte';
	import { MINUTE_BANDS, MINUTE_RAMP } from './profile.js';

	let { title, subtitle, horizon }: { title: string; subtitle: string; horizon: number | null } =
		$props();
</script>

<ClassLegend {title} {subtitle} bands={MINUTE_BANDS} ramp={MINUTE_RAMP} {horizon} />
