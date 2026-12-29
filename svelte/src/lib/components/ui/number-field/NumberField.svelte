<script lang="ts">
	import { Input } from '#lib/components/ui/input/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatNumber } from '#lib/utils.js';
	import type { FieldControl } from '#lib/components/ui/field/index.js';

	// A number with its unit and limits. Only a number within them is passed on; anything
	// else stays in the field, and `onproblem` says why.
	let {
		value,
		onchange,
		onproblem,
		min,
		above,
		max,
		integer = false,
		optional = false,
		unit,
		placeholder,
		...control
	}: Partial<FieldControl> & {
		value: number | null;
		onchange: (value: number | null) => void;
		/** Null: what is in the field can be used. */
		onproblem?: (problem: string | null) => void;
		min?: number;
		/** As `min`, without the number itself. */
		above?: number;
		max?: number;
		integer?: boolean;
		/** Empty is an answer: no value. */
		optional?: boolean;
		unit?: string;
		placeholder?: string;
	} = $props();

	// What is typed, as it is typed ("1.0" on the way to 1.05), while the value is still the
	// one it stands for.
	let typing = $state.raw<{ text: string; value: number | null } | null>(null);
	const text = $derived(
		typing?.value === value ? typing.text : value === null ? '' : String(value)
	);

	function problemOf(typed: number | null, unreadable: boolean): string | null {
		if (typed === null && optional && !unreadable) return null;
		const within =
			typed !== null &&
			Number.isFinite(typed) &&
			(min === undefined || typed >= min) &&
			(above === undefined || typed > above) &&
			(max === undefined || typed <= max) &&
			(!integer || Number.isInteger(typed));
		if (within) return null;
		const [low, high] = [min, max].map((limit) =>
			limit === undefined ? '' : formatNumber(limit, { useGrouping: false })
		);
		if (low && high)
			return (integer ? m.number_whole_between : m.number_between)({ min: low, max: high });
		if (above !== undefined)
			return m.number_above({ min: formatNumber(above, { useGrouping: false }) });
		return low ? m.number_at_least({ min: low }) : m.number_required();
	}

	function read(field: HTMLInputElement): void {
		const typed = field.value === '' ? null : field.valueAsNumber;
		const problem = problemOf(typed, field.validity.badInput);
		typing = { text: field.value, value: problem ? value : typed };
		onproblem?.(problem);
		if (!problem && typed !== value) onchange(typed);
	}
</script>

<div class="flex items-center gap-2">
	<Input
		type="number"
		inputmode={integer && (min ?? above ?? -1) >= 0 ? 'numeric' : 'decimal'}
		step={integer ? 1 : 'any'}
		{min}
		{max}
		{placeholder}
		class="w-32"
		value={text}
		oninput={(event) => read(event.currentTarget)}
		{...control}
	/>
	{#if unit}<span class="text-muted-foreground text-sm">{unit}</span>{/if}
</div>
