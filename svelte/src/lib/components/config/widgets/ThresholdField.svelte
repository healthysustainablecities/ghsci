<script lang="ts">
	import type { ComponentProps } from '@sjsf/form';

	import ThresholdControl from '#lib/components/settings/ThresholdControl.svelte';
	import { disabledThreshold } from '#lib/stores/project/defaults.js';
	import type { ThresholdCfg } from '#lib/stores/project/types.js';

	// Custom OBJECT field for a `Threshold` value-object: render the app's existing
	// ThresholdControl so a generated threshold looks and behaves exactly like the hand-built
	// ones. SJSF hands us the whole object as `value`; we keep a local editable copy and write
	// the snapshot back through `value` on every change — a reassignment, so SJSF's value Bind
	// (and thus the draft autosave) reliably fires, where nested in-place mutation might not.
	let { value = $bindable(), config, uiOption }: ComponentProps['objectField'] = $props();

	const seed = (value as ThresholdCfg | undefined) ?? disabledThreshold();
	let local = $state<ThresholdCfg>({ ...seed });
	$effect(() => {
		value = $state.snapshot(local) as unknown as typeof value;
	});

	// Label + description come from the field (forwarded via ui:options by the mapper, since a
	// $ref property loses them under draft-07), falling back to the field title. Copy lives in
	// Pydantic, not the editor.
	const label = $derived(uiOption('title') || config.title || 'Minimum value');
	const description = $derived(uiOption('description'));
</script>

<ThresholdControl bind:threshold={local} {label} {description} />
