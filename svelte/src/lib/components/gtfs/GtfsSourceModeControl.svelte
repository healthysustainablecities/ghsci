<script lang="ts">
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';

	export type GtfsSourceMode = 'upload' | 'fetch';

	let {
		value,
		onchange
	}: {
		value: GtfsSourceMode;
		onchange: (value: GtfsSourceMode) => void;
	} = $props();
</script>

<div class="space-y-2">
	<Label for="gtfs-mode">Source</Label>
	<Select
		id="gtfs-mode"
		{value}
		onchange={(e) => onchange(e.currentTarget.value as GtfsSourceMode)}
	>
		<option value="fetch">Find verified feed for my region</option>
		<option value="upload">Upload GTFS .zip feed</option>
	</Select>
</div>
