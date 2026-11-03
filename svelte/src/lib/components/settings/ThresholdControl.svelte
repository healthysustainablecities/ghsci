<script lang="ts">
	// The standard control for a `Threshold` config value-object (an ingestion
	// filter): an enable toggle + a value input. Reused wherever a filterable
	// layer exposes a threshold, so every threshold reads and behaves the same.
	// `missingLabel` opts a layer into the missing-value policy (keep/drop) — only
	// shown for layers whose attribute can legitimately be absent.
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { numberOrNull } from '#lib/utils.js';
	import type { ThresholdCfg } from '#lib/stores/project/types.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		threshold = $bindable(),
		label,
		unit,
		description,
		missingLabel
	}: {
		threshold: ThresholdCfg;
		label: string;
		unit?: string;
		description?: string;
		// When set, expose the keep/drop choice for features lacking the value,
		// using this as the question label (e.g. "Origins with no population data").
		missingLabel?: string;
	} = $props();
	const uid = $props.id();

	function onValue(e: Event & { currentTarget: HTMLInputElement }) {
		// Keep the last valid value on blank/non-numeric: the input only shows while
		// enabled, and the backend rejects enabled+null — so never write null here.
		const n = numberOrNull(e.currentTarget.value);
		if (n !== null && Number.isFinite(n)) threshold.value = n;
	}

	function onToggle(enabled: boolean) {
		threshold.enabled = enabled;
		// An enabled threshold must carry a value (backend rejects enabled+null);
		// 1 is a sensible floor for every unit (1 person / 1 ha).
		if (enabled && threshold.value == null) threshold.value = 1;
		// Seed the missing-value policy so its Select is never bound to undefined.
		if (enabled && missingLabel && threshold.on_missing == null) threshold.on_missing = 'drop';
	}

	const ON_MISSING = [
		{ value: 'drop', label: m.settings_threshold_drop() },
		{ value: 'keep', label: m.settings_threshold_keep() }
	] as const;
</script>

<div class="space-y-2">
	<div class="flex items-center justify-between gap-3">
		<span id="{uid}-label" class="text-sm font-medium">{label}</span>
		<Switch aria-labelledby="{uid}-label" checked={threshold.enabled} onCheckedChange={onToggle} />
	</div>
	{#if description}
		<p class="text-muted-foreground text-xs">{description}</p>
	{/if}
	{#if threshold.enabled}
		<div class="flex items-center gap-2">
			<Input
				type="number"
				aria-labelledby="{uid}-label"
				min="0"
				step="any"
				class="w-32"
				value={threshold.value ?? ''}
				oninput={onValue}
			/>
			{#if unit}<span class="text-muted-foreground text-xs">{unit}</span>{/if}
		</div>
		{#if missingLabel}
			<div class="space-y-1 pt-1">
				<span class="text-muted-foreground text-xs">{missingLabel}</span>
				<Select bind:value={threshold.on_missing} class="w-40" options={ON_MISSING} />
			</div>
		{/if}
	{/if}
</div>
