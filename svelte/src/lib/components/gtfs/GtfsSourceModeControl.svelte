<script lang="ts">
	import { SelectField } from '#lib/components/ui/select/index.js';

	export type GtfsSourceMode = 'upload' | 'fetch';

	let {
		value,
		onchange
	}: {
		value: GtfsSourceMode;
		onchange: (value: GtfsSourceMode) => void;
	} = $props();

	const MODES = [
		{ value: 'fetch', label: 'Find verified feed for my region' },
		{ value: 'upload', label: 'Upload GTFS .zip feed' }
	] as const satisfies readonly { value: GtfsSourceMode; label: string }[];
</script>

<SelectField id="gtfs-mode" label="Source" {value} options={MODES} onvalue={onchange} />
