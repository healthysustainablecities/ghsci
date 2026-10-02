<script lang="ts">
	import { Label } from '#lib/components/ui/label/index.js';
	import { DatePicker } from '#lib/components/ui/date-picker/index.js';

	let {
		value,
		error = null,
		onchange
	}: {
		value: string;
		error?: string | null;
		onchange: (value: string) => void;
	} = $props();
</script>

<div class="space-y-2">
	<Label for="gtfs-date">Representative service date</Label>
	<DatePicker
		id="gtfs-date"
		{value}
		aria-invalid={!!error}
		onValueChange={(next) => onchange(next)}
	/>
	<p class="text-muted-foreground text-xs">
		A typical service day (e.g. a midweek Wednesday) used for every GTFS feed.
	</p>
	{#if error}
		<p class="text-destructive text-sm" role="alert">{error}</p>
	{/if}
</div>
