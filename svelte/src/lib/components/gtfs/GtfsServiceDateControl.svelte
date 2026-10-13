<script lang="ts">
	import { Label } from '#lib/components/ui/label/index.js';
	import { DatePicker } from '#lib/components/ui/date-picker/index.js';
	import * as m from '#lib/paraglide/messages.js';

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
	<Label for="gtfs-date">{m.gtfs_date()}</Label>
	<DatePicker
		id="gtfs-date"
		{value}
		aria-invalid={!!error}
		onValueChange={(next) => onchange(next)}
	/>
	<p class="text-muted-foreground text-xs">{m.gtfs_date_hint()}</p>
	{#if error}
		<p class="text-destructive text-sm" role="alert">{error}</p>
	{/if}
</div>
