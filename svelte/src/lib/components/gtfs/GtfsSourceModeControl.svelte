<script lang="ts">
	import { SelectField } from '#lib/components/ui/select/index.js';
	import * as m from '#lib/paraglide/messages.js';

	export type GtfsSourceMode = 'upload' | 'fetch';

	let {
		value,
		onchange
	}: {
		value: GtfsSourceMode;
		onchange: (value: GtfsSourceMode) => void;
	} = $props();

	const MODES = [
		{ value: 'fetch', label: m.gtfs_mode_fetch() },
		{ value: 'upload', label: m.gtfs_mode_upload() }
	] as const satisfies readonly { value: GtfsSourceMode; label: string }[];
</script>

<SelectField
	id="gtfs-mode"
	label={m.settings_source()}
	{value}
	options={MODES}
	onvalue={onchange}
/>
